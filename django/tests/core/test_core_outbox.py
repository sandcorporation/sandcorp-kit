"""Outbox·워커 — 같은 트랜잭션·임대·재조회·dead·박동·`/readyz`(spec/modules/core.md)."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime

import pytest
from django.core.management import call_command
from django.db import connection, transaction
from django.test import Client, override_settings

from sandcorp_kit.core import outbox, worker
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import current_tenant, with_tenant
from sandcorp_kit.core.errors import Rejected, Transient
from sandcorp_kit.core.ext.testing import for_this_test
from sandcorp_kit.core.models import Outbox, Tenant, WorkerHeartbeat
from tests.vectors import Case, cases, load

TOPIC = "test.effect"
START = datetime(2026, 3, 2, 9, 0, tzinfo=UTC)


class Crash(BaseException):
    pass


@dataclass
class Effect:
    """시험 처리기. 보낸 키를 `sent` 에 쌓고, `lookup` 은 `sent` 를 본다(`can_lookup`)."""

    sent: list[str] = field(default_factory=list)
    tenants: list[str] = field(default_factory=list)
    fail: list[Exception] = field(default_factory=list)
    crash_after_send: bool = False
    can_lookup: bool = True
    failures: list[str] = field(default_factory=list)

    def send(self, row: Outbox) -> None:
        if self.fail:
            raise self.fail.pop(0)
        self.sent.append(row.idempotency_key)
        self.tenants.append(current_tenant().slug)
        if self.crash_after_send:
            self.crash_after_send = False
            raise Crash

    def lookup(self, row: Outbox) -> outbox.Seen:
        if not self.can_lookup:
            return outbox.Seen.UNKNOWN
        return outbox.Seen.DONE if row.idempotency_key in self.sent else outbox.Seen.NOT_FOUND

    def failed(self, row: Outbox, error: str) -> None:
        self.failures.append(f"{row.status}:{error}")


@pytest.fixture
def effect() -> Iterator[Effect]:
    handler = Effect()
    for_this_test(outbox.HANDLERS.override({TOPIC: handler}))
    yield handler


@pytest.fixture
def clock() -> Iterator[FixedClock]:
    with use_clock(FixedClock(START)) as value:
        assert isinstance(value, FixedClock)
        yield value


@pytest.fixture
def tenant(db: None) -> Tenant:
    return Tenant.objects.create(slug="hanbit", name="한빛")


def _enqueue(tenant: Tenant, key: str = "k1", **kwargs: object) -> Outbox:
    with with_tenant(tenant):
        return outbox.enqueue(TOPIC, {"n": 1}, idempotency_key=key, **kwargs)  # type: ignore[arg-type]


def _row(key: str = "k1") -> Outbox:
    return Outbox.objects.get(topic=TOPIC, idempotency_key=key)


def test_rolled_back_transaction_leaves_no_row(tenant: Tenant, effect: Effect) -> None:
    with pytest.raises(RuntimeError), transaction.atomic():
        _enqueue(tenant)
        raise RuntimeError("업무 실패")
    assert not Outbox.objects.exists()


def test_same_key_is_one_row(tenant: Tenant, effect: Effect, clock: FixedClock) -> None:
    first = _enqueue(tenant)
    second = _enqueue(tenant)
    assert first.pk == second.pk
    assert Outbox.objects.count() == 1
    assert first.tenant_id == tenant.pk


def test_unknown_topic_is_refused(tenant: Tenant) -> None:
    with pytest.raises(LookupError), with_tenant(tenant):
        outbox.enqueue("no.such", {}, idempotency_key="x")


def test_worker_sends_in_row_tenant(tenant: Tenant, effect: Effect, clock: FixedClock) -> None:
    _enqueue(tenant)
    tally = worker.run_once("w1")
    assert (tally.done, effect.sent, effect.tenants) == (1, ["k1"], ["hanbit"])
    row = _row()
    assert (row.status, row.attempts, row.locked_until) == ("done", 1, None)
    assert worker.run_once("w1").done == 0  # 다시 보내지 않는다


def test_not_before_due_at(tenant: Tenant, effect: Effect, clock: FixedClock) -> None:
    _enqueue(tenant, due_at=datetime(2026, 3, 2, 10, 0, tzinfo=UTC))
    assert worker.run_once("w1").done == 0
    clock.advance(3600)
    assert worker.run_once("w1").done == 1


def test_retry_schedule_then_dead_on_eighth(
    tenant: Tenant, effect: Effect, clock: FixedClock
) -> None:
    effect.fail = [Transient(f"끊김 {i}") for i in range(8)]
    _enqueue(tenant)
    waits = []
    for _ in range(7):
        assert worker.run_once("w1").retried == 1
        row = _row()
        waits.append(round((row.due_at - clock.now()).total_seconds() / 60))
        clock.at = row.due_at
    assert waits == list(outbox.RETRY_MINUTES)
    assert worker.run_once("w1").dead == 1
    row = _row()
    assert (row.status, row.attempts, row.last_error) == ("dead", 8, "끊김 7")
    assert effect.failures == ["dead:끊김 7"]


def test_give_up_is_dead_at_once(tenant: Tenant, effect: Effect, clock: FixedClock) -> None:
    effect.fail = [Rejected("번호 오류")]
    _enqueue(tenant)
    assert worker.run_once("w1").dead == 1
    assert _row().status == "dead"


def test_crash_after_send_is_not_sent_twice(
    tenant: Tenant, effect: Effect, clock: FixedClock
) -> None:
    """보낸 뒤 완료 기록 전에 죽음 → 임대 만료 뒤 재조회로 완료, 송신 1회."""
    effect.crash_after_send = True
    _enqueue(tenant)
    with pytest.raises(Crash):
        worker.run_once("w1")
    assert _row().status == "sending"
    assert worker.run_once("w2").done == 0  # 임대 중에는 아무도 집지 않는다
    clock.advance(outbox.LEASE.total_seconds() + 1)
    assert worker.run_once("w2").done == 1
    assert effect.sent == ["k1"]
    assert _row().status == "done"


def test_crash_before_send_resends_after_lease(
    tenant: Tenant, effect: Effect, clock: FixedClock
) -> None:
    effect.fail = [Crash()]  # type: ignore[list-item]  # 보내기 전에 죽음
    _enqueue(tenant)
    with pytest.raises(Crash):
        worker.run_once("w1")
    clock.advance(outbox.LEASE.total_seconds() + 1)
    assert worker.run_once("w2").done == 1
    assert effect.sent == ["k1"]


def test_reclaimed_without_lookup_is_unknown(
    tenant: Tenant, effect: Effect, clock: FixedClock
) -> None:
    effect.crash_after_send = True
    effect.can_lookup = False
    _enqueue(tenant)
    with pytest.raises(Crash):
        worker.run_once("w1")
    clock.advance(outbox.LEASE.total_seconds() + 1)
    assert worker.run_once("w2").unknown == 1
    assert _row().status == "unknown"
    assert effect.sent == ["k1"]
    assert effect.failures[0].startswith("unknown:")


@pytest.mark.django_db(transaction=True)
def test_two_workers_never_claim_the_same_row(effect: Effect) -> None:
    """SKIP LOCKED: 한 워커가 행을 잠근 동안 다른 워커는 그 행을 건너뛴다(서버 DB)."""
    if connection.vendor == "sqlite":
        pytest.skip("SQLite 는 행 잠금이 없다 — PostgreSQL·MySQL 칸에서 돈다")
    tenant = Tenant.objects.create(slug="hanbit", name="한빛")
    with use_clock(FixedClock(START)):
        _enqueue(tenant, "a")
        _enqueue(tenant, "b")
    locked = threading.Event()
    release = threading.Event()
    other: list[list[str]] = []

    def hold() -> None:
        try:
            with transaction.atomic():
                list(Outbox.objects.select_for_update().filter(idempotency_key="a"))
                locked.set()
                release.wait(5)
        finally:
            connection.close()

    def claim() -> None:
        try:
            with use_clock(FixedClock(START)):
                other.append([r.idempotency_key for r, _ in worker.claim("w2")])
        finally:
            connection.close()

    holder = threading.Thread(target=hold)
    holder.start()
    assert locked.wait(5)
    claimer = threading.Thread(target=claim)
    claimer.start()
    claimer.join(5)
    release.set()
    holder.join(5)
    assert other == [["b"]]


@pytest.mark.django_db
def test_kit_worker_once_beats_and_sends(
    tenant: Tenant, effect: Effect, clock: FixedClock, capsys: pytest.CaptureFixture[str]
) -> None:
    _enqueue(tenant)
    call_command("kit_worker", "--once", "--id", "w1")
    assert "done=1" in capsys.readouterr().out
    assert WorkerHeartbeat.objects.get(worker_id="w1").at == START


CORE_CHECKS = frozenset({"db", "outbox", "worker", "ops"})


@pytest.mark.django_db
@override_settings(SANDCORP_KIT={"TENANCY": "multi", "OUTBOX_MAX_LAG": 600})
def test_readyz(tenant: Tenant, effect: Effect, clock: FixedClock) -> None:
    client = Client()

    def ready() -> tuple[int, object]:
        response = client.get("/readyz")
        checks = response.json()[
            "checks"
        ]  # 설치한 모듈이 더하는 항목(privacy)은 여기서 보지 않는다
        return response.status_code, {k: v for k, v in checks.items() if k in CORE_CHECKS}

    assert ready() == (503, {"db": "ok", "outbox": "ok", "worker": "stale", "ops": "ok"})
    worker.beat("w1")
    assert ready() == (200, {"db": "ok", "outbox": "ok", "worker": "ok", "ops": "ok"})
    _enqueue(tenant)
    clock.advance(90)
    assert ready()[0] == 200  # 90초째 박동은 받는다
    clock.advance(511)
    assert ready() == (503, {"db": "ok", "outbox": "backlog:1", "worker": "stale", "ops": "ok"})
    worker.beat("w1")
    worker.run_once("w1")
    assert ready() == (200, {"db": "ok", "outbox": "ok", "worker": "ok", "ops": "ok"})


@pytest.mark.parametrize(
    "case", cases(load("core/outbox-retry.json"), {"max_attempts", "failures"})
)
def test_retry_vector(tenant: Tenant, effect: Effect, clock: FixedClock, case: Case) -> None:
    failures = int(case["failures"])
    effect.fail = [Transient(f"끊김 {i}") for i in range(failures)]
    _enqueue(tenant, max_attempts=case["max_attempts"])
    waits = []
    while _row().status == "pending":
        worker.run_once("w1")
        row = _row()
        if row.status == "pending":
            waits.append(round((row.due_at - clock.now()).total_seconds() / 60))
            clock.at = row.due_at
    row = _row()
    assert {"waits_minutes": waits, "status": row.status, "attempts": row.attempts} == case[
        "expect"
    ]


@pytest.mark.parametrize("late", [Transient("늦은 실패"), Rejected("늦은 포기")])
def test_late_worker_cannot_overwrite_final_state(
    tenant: Tenant, effect: Effect, clock: FixedClock, late: Exception
) -> None:
    """임대를 넘긴 늦은 워커는 새 주인이 쓴 끝 상태를 덮지 못한다."""
    _enqueue(tenant)
    normal = effect.send

    def slow(row: Outbox) -> None:
        clock.advance(outbox.LEASE.total_seconds() + 1)
        effect.send = normal  # type: ignore[method-assign]
        assert worker.run_once("w2").done == 1  # 새 주인이 다시 집어 끝낸다
        raise late

    effect.send = slow  # type: ignore[method-assign]
    tally = worker.run_once("w1")
    row = _row()
    assert (row.status, row.attempts, row.last_error) == ("done", 2, "")
    assert effect.sent == ["k1"] and effect.failures == []
    assert tally.retried == 0 and tally.dead == 0


def test_unexpected_error_is_retried_per_row(
    tenant: Tenant, effect: Effect, clock: FixedClock
) -> None:
    """처리기의 예상 밖 예외는 그 행만 재시도로 — 묶음의 다른 행은 그대로 보낸다."""
    _enqueue(tenant, "k1")
    _enqueue(tenant, "k2")
    effect.fail = [ValueError("boom")]
    tally = worker.run_once("w1")
    assert (tally.retried, tally.done) == (1, 1)
    rows = {r.idempotency_key: r for r in Outbox.objects.filter(topic=TOPIC)}
    [failed] = [r for r in rows.values() if r.status == "pending"]
    assert "ValueError" in failed.last_error
    assert effect.sent == [k for k, r in rows.items() if r.status == "done"]


def _handler_a(row: Outbox) -> None: ...


def _handler_b(row: Outbox) -> None: ...


def test_function_handlers_of_other_functions_conflict() -> None:
    """같은 topic 에 `FunctionHandler(f1)`·`(f2)` — 클래스가 같아도 함수가 다르면 겹침이다."""
    identity = outbox.HANDLERS.identity
    assert identity(outbox.FunctionHandler(_handler_a)) != identity(
        outbox.FunctionHandler(_handler_b)
    )
    assert identity(outbox.FunctionHandler(_handler_a)) == identity(
        outbox.FunctionHandler(_handler_a, seen=lambda row: outbox.Seen.DONE)
    )  # 같은 함수의 다시 선언(메타데이터만 다름)은 갱신
