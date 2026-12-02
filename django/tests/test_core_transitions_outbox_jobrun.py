"""Outbox·JobRun 전이표(M0.2 ②) — 표 = 벡터, 입구마다 성공·거부, Outbox `requeue`.

임대 경계·길이·E2 회귀는 `test_vectors_core_compat_transitions.py` 가 지금 동작 그대로 본다.
두 연결의 같은 행 경합은 `test_core_transitions.py`(PostgreSQL·MySQL)가 본다.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from io import StringIO

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from sandcorp_kit.core import outbox, worker
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.errors import KitConfigError, NotFound, Rejected, Transient
from sandcorp_kit.core.ext.testing import for_this_test
from sandcorp_kit.core.models import Outbox
from sandcorp_kit.core.outbox import OUTBOX
from sandcorp_kit.core.transitions import IllegalTransition
from sandcorp_kit.jobs import calls, registry, runner
from sandcorp_kit.jobs.models import WHOLE, JobRun
from sandcorp_kit.jobs.registry import JobContext, periodic
from sandcorp_kit.jobs.runner import RUNS
from tests import event_compat
from tests.vectors import load

START = datetime(2026, 3, 2, 9, 0, tzinfo=UTC)
TOPIC = "test.requeue"
S = Outbox.Status
R = JobRun.Status

pytestmark = pytest.mark.django_db


@pytest.fixture
def clock() -> Iterator[FixedClock]:
    with use_clock(FixedClock(START)) as value:
        assert isinstance(value, FixedClock)
        yield value


class _Handler:
    def __init__(self) -> None:
        self.sent = 0
        self.error: Exception | None = None
        self.seen = outbox.Seen.NOT_FOUND

    def send(self, row: Outbox) -> None:
        self.sent += 1
        if self.error is not None:
            raise self.error

    def lookup(self, row: Outbox) -> outbox.Seen:
        return self.seen

    def failed(self, row: Outbox, error: str) -> None:
        pass


@pytest.fixture
def handler() -> Iterator[_Handler]:
    found = _Handler()
    for_this_test(outbox.HANDLERS.override({TOPIC: found}))
    yield found
    outbox._requeue_checks.pop(TOPIC, None)


def _row(**fields: object) -> Outbox:
    values: dict[str, object] = {"due_at": START, "created_at": START, **fields}
    return Outbox.objects.create(topic=TOPIC, idempotency_key="k", payload={}, **values)


# --- 표 = 벡터 ---


@pytest.mark.parametrize(
    ("machine", "name"),
    [(OUTBOX, "core/outbox/transitions.json"), (RUNS, "jobs/transitions.json")],
)
def test_table_matches_vector(machine: object, name: str) -> None:
    assert isinstance(machine, type(OUTBOX))
    assert machine.as_table() == load(name)


def test_targets_left_unmoved_list() -> None:
    from sandcorp_kit.core.transitions import UNMOVED

    assert "kit_core.Outbox" not in UNMOVED and "kit_jobs.JobRun" not in UNMOVED


# --- Outbox 입구 ---


def test_outbox_enqueue_only_initial_state(clock: FixedClock, handler: _Handler) -> None:
    row = outbox.enqueue(TOPIC, {}, idempotency_key="a")
    assert row.status == S.PENDING
    with pytest.raises(IllegalTransition):
        OUTBOX.check_initial(S.DONE)


@pytest.mark.parametrize(
    ("error", "status"),
    [
        (None, S.DONE),
        (Transient("잠깐"), S.PENDING),
        (Rejected("안 됨"), S.DEAD),
    ],
)
def test_outbox_worker_results(
    clock: FixedClock, handler: _Handler, error: Exception | None, status: str
) -> None:
    handler.error = error
    row = _row()
    worker.run_once("w1")
    row.refresh_from_db()
    assert (row.status, row.attempts, row.locked_until) == (status, 1, None)


@pytest.mark.parametrize(
    ("seen", "status"), [(outbox.Seen.DONE, S.DONE), (outbox.Seen.UNKNOWN, S.UNKNOWN)]
)
def test_outbox_lookup_result(
    clock: FixedClock, handler: _Handler, seen: outbox.Seen, status: str
) -> None:
    handler.seen = seen
    row = _row(status=S.SENDING, attempts=1, locked_until=START - timedelta(seconds=1))
    worker.run_once("w1")
    row.refresh_from_db()
    assert (row.status, handler.sent) == (status, 0)


@pytest.mark.parametrize("edge", ["finish", "retry", "give_up", "uncertain"])
def test_outbox_result_edges_refuse_other_states(edge: str) -> None:
    row = _row(status=S.PENDING)
    assert OUTBOX.transition(Outbox.objects, row.pk, edge) == 0
    with pytest.raises(IllegalTransition):
        OUTBOX.transition_or_raise(Outbox.objects, row.pk, edge)
    row.refresh_from_db()
    assert row.status == S.PENDING


def test_outbox_result_write_with_lost_lease_is_zero_rows(clock: FixedClock) -> None:
    row = _row(status=S.SENDING, attempts=2)
    stale = Outbox.objects.get(pk=row.pk)
    stale.attempts = 1
    assert worker._finish(stale, None, S.DONE, "") is False
    row.refresh_from_db()
    assert row.status == S.SENDING


def test_outbox_pick_refuses_done_row(clock: FixedClock) -> None:
    row = _row(status=S.DONE)
    assert OUTBOX.transition(Outbox.objects, row.pk, "pick", attempts=5) == 0


def test_call_cancel_pending_only(clock: FixedClock) -> None:
    row = Outbox.objects.create(
        topic=calls.TOPIC,
        idempotency_key="c",
        payload={},
        due_at=START + timedelta(hours=1),
        created_at=START,
    )
    calls.cancel(row)
    row.refresh_from_db()
    assert (row.status, row.last_error) == (S.DONE, calls.CANCELLED)
    with pytest.raises(calls.CallNotQueued):
        calls.cancel(row)


# --- Outbox requeue ---


@pytest.mark.parametrize("status", [S.DEAD, S.UNKNOWN])
def test_requeue_dead_or_unknown(clock: FixedClock, handler: _Handler, status: str) -> None:
    row = _row(status=status, attempts=8, finished_at=START, due_at=START - timedelta(days=1))
    clock.advance(60)

    back = outbox.requeue(row.pk, actor="test")

    row.refresh_from_db()
    assert (row.status, row.attempts, row.max_attempts) == (S.PENDING, 8, 16)
    assert (row.due_at, row.finished_at, row.locked_until) == (
        START + timedelta(minutes=1),
        None,
        None,
    )
    assert (back.status, back.max_attempts) == (S.PENDING, 16)


@pytest.mark.parametrize("status", [S.PENDING, S.SENDING, S.DONE])
def test_requeue_refuses_other_states(clock: FixedClock, handler: _Handler, status: str) -> None:
    row = _row(status=status, attempts=3)
    with pytest.raises(IllegalTransition):
        outbox.requeue(row.pk, actor="test")
    row.refresh_from_db()
    assert (row.status, row.attempts, row.max_attempts) == (status, 3, 8)


def test_requeue_missing_row() -> None:
    with pytest.raises(NotFound):
        outbox.requeue("01HZZZZZZZZZZZZZZZZZZZZZZZ", actor="test")


def test_requeue_old_attempts_write_is_zero_rows(clock: FixedClock, handler: _Handler) -> None:
    """ABA — 재큐가 `attempts` 를 되돌리지 않으므로 늦은 옛 워커의 마감은 맞지 않는다."""
    _row()
    handler.error = Rejected("안 됨")
    [(old, _)] = worker.claim("w1")
    assert worker._finish(old, None, S.DEAD, "x")
    outbox.requeue(old.pk, actor="test")
    worker.claim("w2")

    assert worker._finish(old, None, S.DONE, "") is False
    old.refresh_from_db()
    assert (old.status, old.attempts) == (S.SENDING, 2)


def test_requeue_gives_max_attempts_more_tries(
    clock: FixedClock, handler: _Handler, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 바퀴마다 jobs 의 계획·실행(등록된 주기 작업 전부 — 시험 전체를 모으면 더 늘어난다)이 따라
    # 돌면 CPU 가 대부분 거기 든다. 이 시험이 보는 것은 아웃박스 재시도뿐이다.
    monkeypatch.setattr(worker, "_extra_steps", [])
    row = _row(status=S.DEAD, attempts=8)
    outbox.requeue(row.pk, actor="test")
    handler.error = Transient("잠깐")

    for _ in range(20):
        worker.run_once("w1")
        clock.advance(86400)

    row.refresh_from_db()
    assert (handler.sent, row.status, row.attempts) == (outbox.MAX_ATTEMPTS, S.DEAD, 16)


def test_requeue_hook_refusal_keeps_row(clock: FixedClock, handler: _Handler) -> None:
    @outbox.requeue_check(TOPIC)
    def too_old(row: Outbox) -> None:
        raise Rejected("기한 밖", code="event_too_old")

    row = _row(status=S.DEAD, attempts=8)
    with pytest.raises(Rejected):
        outbox.requeue(row.pk, actor="test")
    row.refresh_from_db()
    assert (row.status, row.attempts, row.max_attempts) == (S.DEAD, 8, 8)


def test_requeue_hook_twice_is_config_error(handler: _Handler) -> None:
    def first(row: Outbox) -> None:
        return None

    def second(row: Outbox) -> None:
        return None

    outbox.requeue_check(TOPIC)(first)
    outbox.requeue_check(TOPIC)(first)  # 같은 함수 다시 — 무해
    with pytest.raises(KitConfigError):
        outbox.requeue_check(TOPIC)(second)


def test_kit_outbox_requeue_command(clock: FixedClock, handler: _Handler) -> None:
    row = _row(status=S.DEAD, attempts=8)
    out = StringIO()
    call_command("kit_outbox", "requeue", row.pk, stdout=out)
    assert out.getvalue().strip() == f"{row.pk} {TOPIC} pending max_attempts=16"

    with pytest.raises(CommandError):
        call_command("kit_outbox", "requeue", row.pk, stdout=StringIO())


# --- JobRun 입구 ---


@pytest.fixture
def jobs(monkeypatch: pytest.MonkeyPatch) -> None:
    for_this_test(registry.JOBS.override({}, clear=True))


def _run(key: str = "t.job", **fields: object) -> JobRun:
    values: dict[str, object] = {"run_slot": WHOLE, "scheduled_for": START, **fields}
    return JobRun.objects.create(key=key, **values)


def test_jobrun_create_only_initial_states(clock: FixedClock) -> None:
    assert runner.create_run("t.a", WHOLE, START) is not None
    assert runner.create_run("t.b", WHOLE, START, status=R.SKIPPED) is not None
    with pytest.raises(IllegalTransition):
        runner.create_run("t.c", WHOLE, START, status=R.RUNNING)
    assert not JobRun.objects.filter(key="t.c").exists()


def _ok(context: JobContext) -> str:
    return "fine"


def _boom(context: JobContext) -> None:
    raise Transient("잠깐")


def _slow(context: JobContext) -> None:
    from sandcorp_kit.core.clock import clock

    current = clock()
    assert isinstance(current, FixedClock)
    current.advance(120)


@pytest.mark.parametrize(
    ("func", "status", "locked"),
    [(_ok, R.OK, False), (_boom, R.PENDING, True), (_slow, R.TIMEOUT, False)],
)
def test_jobrun_body_results(
    clock: FixedClock, jobs: None, func: object, status: str, locked: bool
) -> None:
    periodic("t.job", scope="global", timeout=60, retries=1)(func)  # type: ignore[arg-type]
    run = _run()
    [(claimed, reclaimed)] = runner.claim("w1")
    runner.process(claimed, reclaimed)
    run.refresh_from_db()
    assert (run.status, run.locked_until is not None) == (status, locked)


def test_jobrun_body_failure_without_retries(clock: FixedClock, jobs: None) -> None:
    periodic("t.job", scope="global")(_boom)
    run = _run()
    [(claimed, reclaimed)] = runner.claim("w1")
    runner.process(claimed, reclaimed)
    run.refresh_from_db()
    assert run.status == R.FAILED


def test_jobrun_result_with_lost_lease_is_zero_rows(clock: FixedClock) -> None:
    run = _run(status=R.RUNNING, attempts=2)
    stale = JobRun.objects.get(pk=run.pk)
    stale.attempts = 1
    assert runner._finish(stale, R.OK) is False
    run.refresh_from_db()
    assert run.status == R.RUNNING


@pytest.mark.parametrize("edge", ["ok", "fail", "timeout", "retry", "close_ok", "close_failed"])
def test_jobrun_edges_refuse_finished_row(edge: str) -> None:
    run = _run(status=R.OK)
    with pytest.raises(IllegalTransition):
        RUNS.transition_or_raise(JobRun.objects, run.pk, edge)


@pytest.mark.parametrize(("child", "parent"), [(R.OK, R.OK), (R.FAILED, R.FAILED)])
def test_jobrun_settle_closes_parent(clock: FixedClock, child: str, parent: str) -> None:
    root = _run(status=R.RUNNING)
    _run(run_slot="t:1", parent=root, status=child)
    assert runner.settle() == 1
    root.refresh_from_db()
    assert root.status == parent


def test_jobrun_settle_skips_leased_parent(clock: FixedClock) -> None:
    root = _run(status=R.RUNNING, locked_until=START + timedelta(minutes=1))
    _run(run_slot="t:1", parent=root, status=R.OK)
    assert runner.settle() == 0
    assert RUNS.transition(JobRun.objects, root.pk, "close_ok") == 0


def test_compat_vector_job_run_failed_global(clock: FixedClock, jobs: None) -> None:
    """호환 벡터 `core/events/jobs.run.failed.json` — 전역 실행."""
    periodic("t.job", scope="global")(_boom)
    _run()
    with event_compat.recording("jobs.run.failed") as seen:
        [(claimed, reclaimed)] = runner.claim("w1")
        runner.process(claimed, reclaimed)
    event_compat.check("global_body_failed", seen, "jobs.run.failed")
