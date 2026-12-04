"""Outbox·JobRun 임대 호환 벡터(`spec/vectors/core/compat/transitions/`) — M0.2 ② 임대 표.

전이표로 옮기기 전에 찍은 지금 동작이다. 옮긴 뒤에도 같아야 한다(임대 의미는 바꾸지 않는다).
마감 쓰기·묶음 사례는 E2(#81) 고침 뒤 동작이다 — 주인 조건에 마감, 행 차례마다 확인·연장.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from sandcorp_kit.core import lease, outbox, worker
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.ext.testing import for_this_test
from sandcorp_kit.core.models import Outbox
from sandcorp_kit.jobs import registry, runner
from sandcorp_kit.jobs.models import WHOLE, JobRun, tenant_slot
from sandcorp_kit.jobs.registry import JobContext, periodic
from tests.vectors import load

OUTBOX = load("core/compat/transitions/outbox.json")
JOBRUN = load("core/compat/transitions/jobrun.json")
START = datetime(2026, 3, 2, 9, 0, tzinfo=UTC)
TOPIC = "test.lease"

pytestmark = pytest.mark.django_db


def _params(items: list[dict[str, Any]]) -> list[Any]:  # Any: pytest.param
    return [pytest.param(item, id=item["name"]) for item in items]


def _at(ms: int | None) -> datetime | None:
    return None if ms is None else START + timedelta(milliseconds=ms)


def _ms(value: datetime | None) -> int | None:
    return None if value is None else round((value - START) / timedelta(milliseconds=1))


@pytest.fixture
def clock() -> Iterator[FixedClock]:
    with use_clock(FixedClock(START)) as value:
        assert isinstance(value, FixedClock)
        yield value


class _Sender:
    def __init__(self, clock: FixedClock, advance_ms: int = 0) -> None:
        self.clock = clock
        self.advance_ms = advance_ms
        self.every = False  # 참이면 보낼 때마다 시계를 민다
        self.during: Callable[[int], None] = lambda n: None  # n 번째 보내기 안에서(시계를 민 뒤)
        self.sent: list[str] = []

    def send(self, row: Outbox) -> None:
        self.sent.append(row.idempotency_key)
        if self.every or len(self.sent) == 1:
            self.clock.advance(self.advance_ms / 1000)
        self.during(len(self.sent))

    def lookup(self, row: Outbox) -> outbox.Seen:
        return outbox.Seen.NOT_FOUND

    def failed(self, row: Outbox, error: str) -> None:
        pass


@pytest.fixture
def sender(clock: FixedClock) -> Iterator[_Sender]:
    handler = _Sender(clock)
    for_this_test(outbox.HANDLERS.override({TOPIC: handler}))
    yield handler


def _outbox_row(key: str, **fields: object) -> Outbox:
    return Outbox.objects.create(
        topic=TOPIC, idempotency_key=key, payload={}, created_at=START, **fields
    )


def test_outbox_lease_is_five_minutes() -> None:
    assert timedelta(milliseconds=OUTBOX["lease_ms"]) == outbox.LEASE


@pytest.mark.parametrize("case", _params(OUTBOX["claim"]))
def test_outbox_claim_boundary(clock: FixedClock, case: dict[str, Any]) -> None:
    row = _outbox_row(
        "k",
        status=case["status"],
        due_at=_at(case["due_ms"]),
        locked_until=_at(case["locked_ms"]),
        attempts=case["attempts"],
    )

    claimed = worker.claim("w1")

    expect = case["expect"]
    row.refresh_from_db()
    assert [r.pk for r, _ in claimed] == ([row.pk] if expect["claimed"] else [])
    if expect["claimed"]:
        assert claimed[0][1] is expect["reclaimed"]
    assert (row.status, row.attempts, _ms(row.locked_until)) == (
        expect["status"],
        expect["attempts"],
        expect["locked_ms"],
    )


@pytest.mark.parametrize("case", _params(OUTBOX["late_finish"]))
def test_outbox_late_finish_after_lease(
    clock: FixedClock, sender: _Sender, case: dict[str, Any]
) -> None:
    """E2(#81) — 임대가 끝난 뒤의 마감 쓰기는 아무도 다시 집지 않았어도 쓰지 않는다.
    정각은 아직 주인 몫이다."""
    _outbox_row("k", due_at=START)
    [(mine, _)] = worker.claim("w1")
    clock.advance(case["advance_ms"] / 1000)
    if case["reclaimed_by_other"]:
        assert len(worker.claim("w2")) == 1

    written = worker._finish(mine, sender, Outbox.Status.DONE, "")

    row = Outbox.objects.get(pk=mine.pk)
    expect = case["expect"]
    assert (int(written), row.status, row.attempts) == (
        expect["written"],
        expect["status"],
        expect["attempts"],
    )


def test_outbox_batch_overrun_skips_expired_tail(clock: FixedClock, sender: _Sender) -> None:
    """E2(#81) — 첫 행이 임대를 넘기면 둘째 행은 차례에 임대를 다시 확인해 건너뛴다.
    남은 행은 만료 회수 몫이다."""
    case = OUTBOX["batch_overrun"]
    sender.advance_ms = case["advance_ms_in_first_send"]
    for key in case["keys"]:
        _outbox_row(key, due_at=START)

    worker.run_once("w1")

    rows = Outbox.objects.filter(topic=TOPIC).order_by("idempotency_key")
    assert len(sender.sent) == case["expect"]["sent_count"]  # 고정 시계: ULID 순서 무작위
    assert [r.status for r in rows] == case["expect"]["status"]


def test_outbox_batch_slow_sends_keep_tail_lease(clock: FixedClock, sender: _Sender) -> None:
    """E2(#81)·#114 — 보내기마다 30초(솔라피 전체 한도) × 20건 = 600초 > 임대 5분이어도, 뒤쪽 행의
    임대가 이어져 다른 워커가 다시 집지 못하고 행마다 한 번만 보낸다."""
    case = OUTBOX["batch_slow_sends"]
    keys = [f"k{i:02d}" for i in range(case["rows"])]
    for key in keys:
        _outbox_row(key, due_at=START)
    sender.advance_ms = case["advance_ms_each_send"]
    sender.every = True
    other: list[int] = []

    def claim_other(n: int) -> None:
        if n == case["other_worker_claims_in_send"]:
            other.append(len(worker.claim("w2")))

    sender.during = claim_other

    worker.run_once("w1")

    expect = case["expect"]
    assert sorted(sender.sent) == keys
    assert other == [expect["other_claimed"]]
    statuses = set(Outbox.objects.filter(topic=TOPIC).values_list("status", flat=True))
    assert statuses == {expect["status"]}


# --- JobRun ---


@pytest.fixture
def jobs(monkeypatch: pytest.MonkeyPatch) -> None:
    for_this_test(registry.JOBS.override({}, clear=True))


def test_jobrun_lease_margin() -> None:
    assert timedelta(milliseconds=JOBRUN["lease_margin_ms"]) == runner.LEASE_MARGIN


@pytest.mark.parametrize("case", _params(JOBRUN["claim"]))
def test_jobrun_claim_boundary(clock: FixedClock, jobs: None, case: dict[str, Any]) -> None:
    run = JobRun.objects.create(
        key="t.none",
        run_slot=WHOLE,
        scheduled_for=START,
        status=case["status"],
        locked_until=_at(case["locked_ms"]),
        attempts=case["attempts"],
    )

    claimed = runner.claim("w1")

    expect = case["expect"]
    run.refresh_from_db()
    assert [r.pk for r, _ in claimed] == ([run.pk] if expect["claimed"] else [])
    if expect["claimed"]:
        assert claimed[0][1] is expect["reclaimed"]
    assert (run.status, run.attempts) == (expect["status"], expect["attempts"])


@pytest.mark.parametrize("case", _params(JOBRUN["lease_length"]))
def test_jobrun_lease_length(clock: FixedClock, jobs: None, case: dict[str, Any]) -> None:
    if case["scope"] is not None:
        periodic("t.job", scope=case["scope"], timeout=case["timeout_s"])(_noop)
    tenant = None
    slot = WHOLE
    if case["slot"] == "tenant":
        from sandcorp_kit.core.models import Tenant

        tenant = Tenant.objects.create(slug="hanbit", name="한빛")
        slot = tenant_slot(tenant.pk)
    run = JobRun.objects.create(
        key="t.job", run_slot=slot, tenant=tenant, scheduled_for=START, status="pending"
    )

    [(claimed, _)] = runner.claim("w1")

    assert claimed.pk == run.pk
    run.refresh_from_db()
    assert _ms(run.locked_until) == case["expect_ms"]


def _noop(run: JobContext) -> None:
    return None


@pytest.mark.parametrize("case", _params(JOBRUN["late_finish"]))
def test_jobrun_late_finish_after_lease(
    clock: FixedClock, jobs: None, case: dict[str, Any]
) -> None:
    """E2(#81) — 본문이 임대를 넘기면 끝 쓰기를 하지 않는다(만료 회수 몫). 정각은 주인 몫."""
    periodic("t.job", scope="global", timeout=case["timeout_s"])(_noop)
    run = JobRun.objects.create(key="t.job", run_slot=WHOLE, scheduled_for=START, status="pending")
    [(mine, _)] = runner.claim("w1")
    clock.advance(case["advance_ms"] / 1000)

    written = runner._finish(mine, "ok")

    run.refresh_from_db()
    expect = case["expect"]
    assert (int(written), run.status) == (expect["written"], expect["status"])


class _Bodies:
    def __init__(self, clock: FixedClock, advance_ms: int, every: bool) -> None:
        self.clock = clock
        self.advance_ms = advance_ms
        self.every = every
        self.during: Callable[[int], None] = lambda n: None
        self.ran: list[str] = []

    def __call__(self, run: JobContext) -> None:
        self.ran.append(run.key)
        if self.every or len(self.ran) == 1:
            self.clock.advance(self.advance_ms / 1000)
        self.during(len(self.ran))


def _job_rows(keys: list[str], timeout_s: int, body: _Bodies) -> None:
    for key in keys:
        # 큰 timeout: 시간 한도로 TIMEOUT 이 되지 않게 본문 시간보다 길게
        periodic(key, scope="global", timeout=timeout_s)(body)
        JobRun.objects.create(key=key, run_slot=WHOLE, scheduled_for=START, status="pending")


def test_jobrun_batch_overrun_skips_expired_tail(clock: FixedClock, jobs: None) -> None:
    """E2(#81) — 첫 본문이 임대를 넘기면 둘째 회차는 차례에 임대를 다시 확인해 건너뛴다."""
    case = JOBRUN["batch_overrun"]
    body = _Bodies(clock, case["advance_ms_in_first_body"], every=False)
    _job_rows(case["keys"], case["timeout_s"], body)

    for (run, reclaimed), rest in lease.turns(runner.claim("w1")):
        runner._keep(rest)
        runner.process(run, reclaimed)

    expect = case["expect"]
    assert len(body.ran) == expect["ran_count"]  # 고정 시계: id 순서 무작위
    statuses = [r.status for r in JobRun.objects.order_by("key")]
    assert statuses == expect["status"]


def test_jobrun_batch_slow_bodies_keep_tail_lease(clock: FixedClock, jobs: None) -> None:
    """E2(#81) — 본문마다 제 임대 안에 끝나도 합이 뒤쪽 회차의 임대를 넘는다. 뒤쪽 임대가 이어져
    다른 워커가 다시 집지 못하고 회차마다 한 번만 돈다."""
    case = JOBRUN["batch_slow_bodies"]
    body = _Bodies(clock, case["advance_ms_each_body"], every=True)
    _job_rows(case["keys"], case["timeout_s"], body)
    other: list[int] = []

    def claim_other(n: int) -> None:
        if n == case["other_worker_claims_in_body"]:
            other.append(len(runner.claim("w2")))

    body.during = claim_other

    runner.step("w1")

    expect = case["expect"]
    assert sorted(body.ran) == case["keys"]
    assert other == [expect["other_claimed"]]
    assert {r.status for r in JobRun.objects.all()} == {expect["status"]}


def _tenants(n: int) -> None:
    from sandcorp_kit.core.models import Tenant

    for i in range(n):
        Tenant.objects.create(slug=f"t{i}", name=f"테넌트{i}")


def test_jobrun_run_now_slow_bodies_keep_tail_lease(clock: FixedClock, jobs: None) -> None:
    """`kit_jobs run`(`run_now`)도 `step` 과 같은 `_keep` 길 — 테넌트 하위 회차가 느려도 뒤쪽
    하위 회차가 다른 워커에게 다시 집히지 않고 한 번씩만 돈다."""
    case = JOBRUN["batch_slow_bodies"]
    _tenants(len(case["keys"]))
    body = _Bodies(clock, case["advance_ms_each_body"], every=True)
    periodic("t.job", scope="tenant", timeout=case["timeout_s"])(body)
    other: list[int] = []

    def claim_other(n: int) -> None:
        if n == case["other_worker_claims_in_body"]:
            other.append(len(runner.claim("w2")))

    body.during = claim_other

    root = runner.run_now("t.job", "w1")

    expect = case["expect"]
    assert len(body.ran) == len(case["keys"])
    assert other == [expect["other_claimed"]]
    assert root.status == expect["status"]
    children = JobRun.objects.filter(parent=root)
    assert {r.status for r in children} == {expect["status"]}
    assert {r.attempts for r in children} == {1}


def test_jobrun_run_now_reclaims_expired_child_once(clock: FixedClock, jobs: None) -> None:
    """`run_now` 가 앞 워커가 죽어 임대가 끝난 하위 회차를 다시 집는다 — 한 번 더 돈다
    (`attempts ≤ retries+1`), 아직 임대 안인 하위 회차는 건드리지 않는다."""
    _tenants(2)
    body = _Bodies(clock, 0, every=True)
    periodic("t.job", scope="tenant", timeout=60, retries=1)(body)
    at = START.replace(microsecond=0)
    runner.create_run("t.job", WHOLE, at)
    root = JobRun.objects.get(key="t.job", run_slot=WHOLE)
    runner._fan_out(root)  # 부모를 펼친 상태(running·임대 없음)로 만든다
    JobRun.objects.filter(pk=root.pk).update(status="running", attempts=1, locked_until=None)
    dead, alive = list(JobRun.objects.filter(parent=root).order_by("pk"))
    JobRun.objects.filter(pk=dead.pk).update(
        status="running", attempts=1, locked_until=START - timedelta(seconds=1)
    )
    JobRun.objects.filter(pk=alive.pk).update(
        status="running", attempts=1, locked_until=START + timedelta(minutes=5)
    )

    root = runner.run_now("t.job", "w1", at=at)

    dead.refresh_from_db()
    alive.refresh_from_db()
    assert len(body.ran) == 1
    assert (dead.status, dead.attempts) == ("ok", 2)
    assert (alive.status, alive.attempts) == ("running", 1)
    assert root.status == "running"
