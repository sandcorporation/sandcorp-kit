"""예약 작업(spec/modules/jobs.md) — periodic·JobRun·임대·놓친 회차·테넌트 하위 실행·schedule_at."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from io import StringIO

import pytest
from django.conf import settings
from django.core.management import call_command
from django.db import connection, transaction
from django.test import override_settings

from sandcorp_kit.core import worker
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import current_tenant, with_tenant
from sandcorp_kit.core.ext.testing import for_this_test
from sandcorp_kit.core.models import Outbox, Tenant
from sandcorp_kit.jobs import calls, registry, runner
from sandcorp_kit.jobs.models import WHOLE, JobRun, tenant_slot
from sandcorp_kit.jobs.registry import JobContext, periodic
from sandcorp_kit.jobs.signals import run_failed
from sandcorp_kit.notify import service as notify
from sandcorp_kit.notify import slots
from sandcorp_kit.notify.fake import FakeChannel, SimulatedCrash
from sandcorp_kit.notify.models import Template

pytestmark = pytest.mark.jobs_step  # 워커 한 바퀴의 jobs 단계를 켠다(conftest.py)

# 서울 02:00 = UTC 전날 17:00
SLOT = datetime(2026, 3, 1, 17, 0, tzinfo=UTC)
SINGLE = {**settings.SANDCORP_KIT, "TENANCY": "single"}


@dataclass
class Calls:
    seen: list[tuple[str, str | None]] = field(default_factory=list)
    fail: set[str] = field(default_factory=set)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def __call__(self, run: JobContext) -> str:
        slug = None if run.tenant is None else run.tenant.slug
        with self.lock:
            self.seen.append((run.key, slug))
        if slug in self.fail:
            raise RuntimeError(f"{slug} 실패")
        if run.tenant is not None:
            assert current_tenant() == run.tenant
        return f"done {slug}"


@pytest.fixture
def jobs(monkeypatch: pytest.MonkeyPatch) -> Iterator[Calls]:
    """데모·MCP 작업을 빼고 이 시험의 작업만 등록한다."""
    for_this_test(registry.JOBS.override({}, clear=True))
    yield Calls()


@pytest.fixture
def clock() -> Iterator[FixedClock]:
    with use_clock(FixedClock(SLOT)) as value:
        assert isinstance(value, FixedClock)
        yield value


def _runs(key: str = "t.job") -> list[tuple[str, str]]:
    return list(
        JobRun.objects.filter(key=key)
        .order_by("scheduled_for", "run_slot")
        .values_list("run_slot", "status")
    )


def _tenants(*slugs: str) -> list[Tenant]:
    return [Tenant.objects.create(slug=s, name=s) for s in slugs]


# --- 놓친 회차 ---


@pytest.mark.django_db
def test_runs_once_per_slot_and_collapses_missed_slots(jobs: Calls, clock: FixedClock) -> None:
    periodic("t.job", scope="global")(jobs)
    worker.run_once("w1")
    worker.run_once("w1")
    assert jobs.seen == [("t.job", None)]
    clock.advance(3 * 86400 + 3600)  # 사흘 놓치고 03:00
    worker.run_once("w1")
    assert jobs.seen == [("t.job", None)] * 2
    assert [r.scheduled_for for r in JobRun.objects.order_by("scheduled_for")] == [
        SLOT,
        SLOT + timedelta(days=3),
    ]


@pytest.mark.django_db
def test_skip_policy_records_late_slot_as_skipped(jobs: Calls, clock: FixedClock) -> None:
    periodic("t.job", scope="global", missed="skip")(jobs)
    clock.advance(runner.MISSED_GRACE.total_seconds())
    worker.run_once("w1")  # 5분 안이면 돈다
    clock.advance(86400 + 3600)
    worker.run_once("w1")
    assert jobs.seen == [("t.job", None)]
    assert _runs() == [(WHOLE, "ok"), (WHOLE, "skipped")]


@pytest.mark.django_db
def test_rare_cron_finds_its_last_slot(jobs: Calls) -> None:
    periodic("t.job", cron="0 2 29 2 *", scope="global")(jobs)  # 2월 29일
    with use_clock(FixedClock(datetime(2027, 3, 1, tzinfo=UTC))):
        worker.run_once("w1")
    assert len(jobs.seen) == 1  # 2024-02-29 회차 하나로 모인다


# --- 테넌트 하위 실행 ---


@pytest.mark.django_db
def test_tenant_job_runs_per_tenant_and_one_failure_does_not_block(
    jobs: Calls, clock: FixedClock
) -> None:
    a, b, c = _tenants("a", "b", "c")
    Tenant.objects.create(slug="off", name="off", status=Tenant.Status.SUSPENDED)
    jobs.fail.add("b")
    failed: list[JobRun] = []

    def on_failed(sender: object, run: JobRun, **kwargs: object) -> None:
        failed.append(run)

    run_failed.connect(on_failed)
    try:
        periodic("t.job")(jobs)
        for _ in range(3):
            worker.run_once("w1")
    finally:
        run_failed.disconnect(on_failed)
    assert sorted(jobs.seen) == [("t.job", "a"), ("t.job", "b"), ("t.job", "c")]
    parent = JobRun.objects.get(run_slot=WHOLE)
    children = {r.tenant_id: r for r in parent.children.all()}
    assert {k: r.status for k, r in children.items()} == {
        a.pk: "ok",
        b.pk: "failed",
        c.pk: "ok",
    }
    assert children[b.pk].run_slot == tenant_slot(b.pk)
    assert "RuntimeError: b 실패" in children[b.pk].error
    assert (parent.status, parent.output) == ("failed", "failed=1 ok=2")
    assert [r.pk for r in failed] == [children[b.pk].pk]


@pytest.mark.django_db
@override_settings(SANDCORP_KIT=SINGLE)
def test_single_tenancy_runs_once_for_default_tenant(jobs: Calls, clock: FixedClock) -> None:
    periodic("t.job")(jobs)
    worker.run_once("w1")
    worker.run_once("w1")
    assert jobs.seen == [("t.job", "default")]
    assert JobRun.objects.get(run_slot=WHOLE).status == "ok"


@pytest.mark.django_db
def test_failure_retries_then_ok(jobs: Calls, clock: FixedClock) -> None:
    attempts: list[int] = []

    def flaky(run: JobContext) -> None:
        attempts.append(run.attempt)
        if run.attempt == 1:
            raise RuntimeError("일시")

    periodic("t.job", scope="global", retries=1)(flaky)
    worker.run_once("w1")
    assert _runs() == [(WHOLE, "pending")]
    worker.run_once("w1")  # 재시도 간격 전
    clock.advance(runner.RETRY_DELAY.total_seconds())
    worker.run_once("w1")
    assert attempts == [1, 2]
    assert _runs() == [(WHOLE, "ok")]


# --- 임대·timeout ---


@pytest.mark.django_db
def test_timeout_is_recorded(jobs: Calls, clock: FixedClock) -> None:
    def slow(run: JobContext) -> str:
        clock.advance(61)
        return "늦음"

    periodic("t.job", scope="global", timeout=60)(slow)
    worker.run_once("w1")
    run = JobRun.objects.get()
    assert (run.status, run.output) == ("timeout", "늦음")
    assert "0:01:01 > 0:01:00" in run.error


@pytest.mark.django_db
def test_hung_run_ends_as_timeout_after_lease(jobs: Calls, clock: FixedClock) -> None:
    def hang(run: JobContext) -> None:
        raise SimulatedCrash  # 프로세스가 죽은 흉내 — 워커가 잡지 않는다

    periodic("t.job", scope="global", timeout=60)(hang)
    with pytest.raises(SimulatedCrash):
        worker.run_once("w1")
    assert _runs() == [(WHOLE, "running")]
    clock.advance(60 + runner.LEASE_MARGIN.total_seconds() + 1)
    worker.run_once("w2")  # 다시 집힌다 — 재시도 횟수(0)를 넘었다
    run = JobRun.objects.get()
    assert (run.status, run.attempts) == ("timeout", 2)


@pytest.mark.django_db
def test_crashed_run_is_rerun_after_lease_with_one_external_effect(
    jobs: Calls, clock: FixedClock
) -> None:
    tenant = Tenant.objects.create(slug="hanbit", name="한빛")
    with with_tenant(tenant):
        Template(key="hello", channel="email", subject="s", body="b").save()
    crashes = [True]

    def mail(run: JobContext) -> None:
        notify.send("hello", to="a@academy.test", idempotency_key=run.idempotency_key)
        if crashes:
            crashes.pop()
            raise SimulatedCrash  # 보낼 것을 쌓은 뒤 완료 기록 전에 죽음

    periodic("t.job", retries=1)(mail)
    fake = FakeChannel()
    with slots.channel.override({"email": fake}):
        worker.run_once("w1")  # 부모 → 하위 생성
        with pytest.raises(SimulatedCrash):
            worker.run_once("w1")
        clock.advance(600 + runner.LEASE_MARGIN.total_seconds() + 1)
        for _ in range(3):
            worker.run_once("w2")
    assert len(fake.sent) == 1
    assert fake.sent[0].idempotency_key.startswith("job:t.job:")
    child = JobRun.objects.get(parent__isnull=False)
    assert (child.status, child.attempts) == ("ok", 2)


@pytest.mark.django_db
def test_lost_lease_result_is_dropped(jobs: Calls, clock: FixedClock) -> None:
    periodic("t.job", scope="global", retries=1)(jobs)
    runner.plan()
    ((first, _),) = runner.claim("w1")
    clock.advance(3600)
    ((second, reclaimed),) = runner.claim("w2")
    assert reclaimed
    runner.process(first, False)  # 늦게 끝난 앞 워커 — 기록하지 않는다
    assert JobRun.objects.get().status == "running"
    runner.process(second, True)
    assert JobRun.objects.get().status == "ok"


# --- 실제 DB 경합(PostgreSQL·MySQL) ---


def _threads(count: int, target: object) -> None:
    barrier = threading.Barrier(count)
    errors: list[BaseException] = []

    def body() -> None:
        try:
            barrier.wait(5)
            target()  # type: ignore[operator]
        except BaseException as error:  # 스레드 오류를 본 스레드로 넘긴다
            errors.append(error)
        finally:
            connection.close()

    threads = [threading.Thread(target=body) for _ in range(count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
    assert not errors, errors


@pytest.mark.django_db(transaction=True)
def test_two_workers_create_each_slot_row_once() -> None:
    """같은 회차 부모·global·하위를 워커 둘이 장벽에 맞춰 동시에 만든다 → 각 1행."""
    if connection.vendor == "sqlite":
        pytest.skip("SQLite 대체 금지 — PostgreSQL·MySQL 칸에서 돈다")
    (tenant,) = _tenants("hanbit")
    parent = runner.create_run("t.parent", WHOLE, SLOT)
    made: list[str] = []
    lock = threading.Lock()

    def create() -> None:
        for key, slot, args in (
            ("t.parent2", WHOLE, {}),
            ("t.global", WHOLE, {}),
            ("t.parent", tenant_slot(tenant.pk), {"tenant": tenant, "parent": parent}),
        ):
            run = runner.create_run(key, slot, SLOT, **args)  # type: ignore[arg-type]
            if run is not None:
                with lock:
                    made.append(key)

    _threads(2, create)
    assert sorted(made) == ["t.global", "t.parent", "t.parent2"]
    assert JobRun.objects.count() == 4


@pytest.mark.django_db(transaction=True)
def test_two_workers_run_each_job_once(jobs: Calls) -> None:
    if connection.vendor == "sqlite":
        pytest.skip("SQLite 대체 금지 — PostgreSQL·MySQL 칸에서 돈다")
    _tenants("a", "b", "c")
    periodic("t.job")(jobs)
    periodic("t.global", scope="global")(jobs)
    with use_clock(FixedClock(SLOT)):

        def turn() -> None:
            for _ in range(3):
                worker.run_once(threading.current_thread().name)

        _threads(2, turn)
    assert sorted(jobs.seen) == [
        ("t.global", None),
        ("t.job", "a"),
        ("t.job", "b"),
        ("t.job", "c"),
    ]
    assert JobRun.objects.count() == 5
    assert set(JobRun.objects.values_list("status", flat=True)) == {"ok"}


# --- schedule_at ---


@calls.task
def remember(note: str) -> None:
    Remembered.notes.append((note, current_tenant().slug))


class Remembered:
    notes: list[tuple[str, str]] = []  # noqa: RUF012 — 시험 기록


@pytest.fixture
def remembered() -> Iterator[list[tuple[str, str]]]:
    Remembered.notes = []
    yield Remembered.notes


@pytest.mark.django_db
def test_schedule_at_runs_in_tenant_at_time(
    remembered: list[tuple[str, str]], clock: FixedClock
) -> None:
    (tenant,) = _tenants("hanbit")
    with with_tenant(tenant), transaction.atomic():
        row = calls.schedule_at(remember, SLOT + timedelta(hours=1), {"note": "내일 수업"})
    assert (row.topic, row.tenant_id, row.payload["func"]) == (
        "jobs.call",
        tenant.pk,
        calls.task_path(remember),
    )
    worker.run_once("w1")
    assert remembered == []
    clock.advance(3600)
    worker.run_once("w1")
    assert remembered == [("내일 수업", "hanbit")]


@pytest.mark.django_db
def test_schedule_at_rolls_back_with_caller(remembered: list[tuple[str, str]]) -> None:
    with pytest.raises(RuntimeError), transaction.atomic():
        calls.schedule_at(remember, SLOT, {"note": "x"})
        raise RuntimeError
    assert not Outbox.objects.filter(topic=calls.TOPIC).exists()


@pytest.mark.django_db
def test_cancelled_call_never_runs_and_claimed_call_cannot_be_cancelled(
    remembered: list[tuple[str, str]], clock: FixedClock
) -> None:
    row = calls.schedule_at(remember, SLOT, {"note": "취소"}, key="r|1")
    assert [r.pk for r in calls.pending("r|")] == [row.pk]
    calls.cancel(row)
    assert calls.pending("r|") == []
    worker.run_once("w1")
    assert remembered == []
    with pytest.raises(calls.CallNotQueued):
        calls.reschedule(row, SLOT)
    other = calls.schedule_at(remember, SLOT, {"note": "집힘"})
    worker.claim("w1")
    with pytest.raises(calls.CallNotQueued) as caught:
        calls.cancel(other)
    assert (caught.value.code, caught.value.status) == ("call_not_queued", 409)


@pytest.mark.django_db
def test_reschedule_and_unregistered_function(
    remembered: list[tuple[str, str]], clock: FixedClock
) -> None:
    row = calls.schedule_at(remember, SLOT, {"note": "옮김"})
    calls.reschedule(row, SLOT + timedelta(days=1))
    worker.run_once("w1")
    assert remembered == []
    with pytest.raises(LookupError):
        calls.schedule_at("os.system", SLOT, {"command": "true"})
    forged = Outbox.objects.create(
        topic=calls.TOPIC,
        payload={"func": "os.system", "args": {"command": "true"}},
        idempotency_key="forged",
        due_at=SLOT,
        created_at=SLOT,
    )
    worker.run_once("w1")
    forged.refresh_from_db()
    assert forged.status == "dead"


# --- 운영 ---


@pytest.mark.django_db
def test_kit_jobs_command(jobs: Calls, clock: FixedClock) -> None:
    periodic("t.job", scope="global", cron="*/30 * * * *")(jobs)
    out = StringIO()
    call_command("kit_jobs", "list", stdout=out)
    assert out.getvalue().split("\t")[:4] == ["t.job", "*/30 * * * *", "Asia/Seoul", "global"]
    assert "next=2026-03-01T17:30:00+00:00" in out.getvalue()
    out = StringIO()
    call_command("kit_jobs", "run", "t.job", stdout=out)
    assert out.getvalue().strip() == "t.job ok done None"
    out = StringIO()
    call_command("kit_jobs", "history", "t.job", stdout=out)
    assert out.getvalue().strip() == "2026-03-01T17:00:00+00:00\tt.job\tok\tdone None"


@pytest.mark.django_db
def test_mcp_purge_is_a_global_periodic_job(clock: FixedClock) -> None:
    job = registry.get("mcp.purge_confirm_tokens")
    assert job is not None and job.scope == "global"
    run = runner.run_now("mcp.purge_confirm_tokens", "w1")
    assert (run.status, run.output) == ("ok", "deleted=0")


def test_periodic_rejects_bad_declarations(jobs: Calls) -> None:
    from sandcorp_kit.core.errors import InvalidArgs

    with pytest.raises(InvalidArgs):
        periodic("t.bad", cron="0 2 * *")
    with pytest.raises(ValueError, match="missed"):
        periodic("t.bad", missed="later")  # type: ignore[arg-type]
    periodic("t.job")(jobs)
    with pytest.raises(ValueError, match="겹친다"):
        periodic("t.job")(lambda run: None)
