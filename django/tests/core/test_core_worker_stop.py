"""종료 신호(`core.shutdown`) — 워커가 새 일을 집지 않고, 도는 일을 끊어 놓아준다
(spec/modules/core.md 「종료 신호」). 입구마다(Outbox·JobRun·`add_step`) 놓아주기·끊기·
결과 기록과의 겹침을 본다.

실제 프로세스에 SIGTERM 을 보내는 시험은 `test_core_worker_stop_process.py`. 여기는 같은
프로세스에서 `Interrupted` 를 올려(알람이 하는 일) 행 상태를 본다 — DB 한 번, 대기 없음.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from datetime import timedelta
from typing import Any

import pytest

from sandcorp_kit.core import outbox, shutdown, worker
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.ext.testing import for_this_test
from sandcorp_kit.core.models import Outbox
from sandcorp_kit.jobs import registry, runner
from sandcorp_kit.jobs.models import WHOLE, JobRun

TOPIC = "test.stop"


@pytest.fixture(autouse=True)
def _clean_shutdown() -> Iterator[None]:
    shutdown.reset()
    yield
    shutdown.reset()


class _Handler:
    """보낸 키를 적고, 키마다 `on_send` 를 부른다(종료 요청·끊김을 흉내낸다)."""

    def __init__(self, on_send: Callable[[Outbox], None] | None = None) -> None:
        self.on_send = on_send
        self.sent: list[str] = []

    def send(self, row: Outbox) -> None:
        self.sent.append(row.idempotency_key)
        if self.on_send is not None:
            self.on_send(row)

    def lookup(self, row: Outbox) -> outbox.Seen:
        return outbox.Seen.NOT_FOUND

    def failed(self, row: Outbox, error: str) -> None:
        return None


def _rows(handler: _Handler, *keys: str) -> None:
    for_this_test(outbox.HANDLERS.override({TOPIC: handler}))
    for index, key in enumerate(keys):
        outbox.enqueue(
            TOPIC,
            {},
            idempotency_key=key,
            due_at=now() - timedelta(seconds=60 - index),
        )


def _state(key: str) -> tuple[str, int, bool, bool]:
    row = Outbox.objects.get(idempotency_key=key)
    return row.status, row.attempts, row.lookup_first, row.locked_until is None


def _claimable() -> dict[str, bool]:
    """다음 워커가 지금 바로 집는 행 — {키: 다시 집힘}."""
    return {row.idempotency_key: reclaimed for row, reclaimed in worker.claim("next")}


# --- 끊김의 성질 ---


def test_interrupted_slips_past_except_exception() -> None:
    def handler_body() -> str:
        try:
            raise shutdown.Interrupted
        except Exception:
            return "swallowed"

    assert not issubclass(shutdown.Interrupted, Exception)
    with pytest.raises(shutdown.Interrupted):
        handler_body()


def test_shield_defers_the_cut_and_raises_once_on_exit() -> None:
    with pytest.raises(shutdown.Interrupted), shutdown.shield():
        shutdown._cut()  # 알람이 쓰기 도중에 울렸다 — 미룬다
        with shutdown.shield():
            shutdown._cut()
        assert shutdown._state.pending
    shutdown._cut()  # 이미 한 번 올렸다 — 더는 올리지 않는다


def test_shield_does_not_mask_the_error_being_raised() -> None:
    with pytest.raises(ValueError), shutdown.shield():
        shutdown._cut()
        raise ValueError


def test_second_signal_cuts_at_once() -> None:
    shutdown._on_term(15, None)  # 첫 신호 — 요청만(알람은 `listen` 안에서만 건다)
    assert shutdown.requested()
    with pytest.raises(shutdown.Interrupted):
        shutdown._on_term(15, None)


def test_budget_keeps_a_reserve_for_cleanup() -> None:
    assert shutdown.STOP_AFTER + shutdown.RESERVE == shutdown.BUDGET == 10.0


# --- Outbox ---


def test_outbox_requested_stop_finishes_the_running_row_and_gives_back_the_rest(db: None) -> None:
    handler = _Handler(lambda row: shutdown.request())  # 첫 행이 도는 중에 종료 요청
    _rows(handler, "a", "b", "c")

    tally = worker.run_once("w1")

    assert handler.sent == ["a"]  # 새 행을 시작하지 않았다
    assert tally.done == 1
    assert _state("a")[0] == "done"
    # 시작하지 않은 행: 시도 횟수가 늘지 않았고 바로 집힌다
    assert _state("b") == ("pending", 0, False, True)
    assert _state("c") == ("pending", 0, False, True)
    assert _claimable() == {"b": False, "c": False}


def test_outbox_cut_gives_back_running_row_as_unsure_and_the_rest_untouched(db: None) -> None:
    def cut(row: Outbox) -> None:
        raise shutdown.Interrupted  # 알람이 보내기 도중에 울렸다

    handler = _Handler(cut)
    _rows(handler, "a", "b")

    with pytest.raises(shutdown.Interrupted):
        worker.run_once("w1")

    # 도는 중이던 행: 시도는 셈에 들고(attempts 1), 밖으로 나갔을 수 있어 `lookup` 부터
    assert _state("a") == ("pending", 1, True, True)
    assert _state("b") == ("pending", 0, False, True)
    assert _claimable() == {"a": True, "b": False}  # a 는 다시 집힘 — lookup 부터
    assert handler.sent == ["a"]


def test_outbox_cut_swallowing_handler_does_not_record_failure(db: None) -> None:
    def swallow(row: Outbox) -> None:
        try:
            raise shutdown.Interrupted
        except Exception:  # 처리기가 모든 예외를 삼키려 해도 끊김은 지나간다
            pass

    _rows(_Handler(swallow), "a")
    with pytest.raises(shutdown.Interrupted):
        worker.run_once("w1")
    row = Outbox.objects.get(idempotency_key="a")
    assert (row.status, row.last_error) == ("pending", "")  # 실패로 적히지 않았다


def test_outbox_reclaimed_row_not_started_goes_back_with_lookup_first(db: None) -> None:
    handler = _Handler(lambda row: shutdown.request())
    _rows(handler, "a", "b")
    past = now() - timedelta(seconds=5)
    Outbox.objects.filter(idempotency_key="b").update(
        status="sending", attempts=2, locked_until=past
    )

    worker.run_once("w1")

    # b 는 앞 워커가 죽은 행 — 시작하지 않았으니 시도는 도로 2, 결과 모름이 남아 lookup 부터
    assert _state("b") == ("pending", 2, True, True)
    assert _claimable() == {"b": True}


def test_outbox_cut_during_result_write_waits_and_row_is_not_rerun(
    db: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    handler = _Handler()
    _rows(handler, "a")
    real = outbox.OUTBOX.transition

    def write_with_cut(*args: Any, **kwargs: Any) -> int:
        if args[2] == "finish":
            shutdown._cut()  # 끝 쓰기 도중에 알람 — 쓰기를 끊지 않는다
        return real(*args, **kwargs)

    monkeypatch.setattr(outbox.OUTBOX, "transition", write_with_cut)

    with pytest.raises(shutdown.Interrupted):  # 쓰기가 끝난 뒤에 끊김을 받는다
        worker.run_once("w1")

    row = Outbox.objects.get(idempotency_key="a")
    assert (row.status, row.attempts, row.finished_at is not None) == ("done", 1, True)
    monkeypatch.undo()
    assert _claimable() == {}  # 끝난 일은 다시 돌지 않는다
    assert handler.sent == ["a"]


def test_outbox_release_only_touches_my_lease(db: None) -> None:
    _rows(_Handler(), "a", "b")
    (a, _), (b, _) = worker.claim("w1")
    # a: 임대가 끝나 남이 다시 집었다(attempts 증가) · b: 이미 끝났다
    Outbox.objects.filter(pk=a.pk).update(attempts=a.attempts + 1)
    Outbox.objects.filter(pk=b.pk).update(status="done")

    assert worker.release(a, unsure=False, sent=False) == 0
    assert worker.release(b, unsure=False, sent=False) == 0
    assert _state("a")[:2] == ("sending", 2)
    assert _state("b")[:2] == ("done", 1)


def test_outbox_requested_before_the_round_picks_nothing(db: None) -> None:
    handler = _Handler()
    _rows(handler, "a")
    shutdown.request()
    tally = worker.run_once("w1")
    assert (tally.rows, handler.sent, _state("a")) == ([], [], ("pending", 0, False, True))


# --- add_step 일거리 ---


def test_extra_step_not_called_once_stop_is_requested(
    db: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []

    def step(wid: str) -> int:
        calls.append(wid)
        return 1

    monkeypatch.setattr(worker, "_extra_steps", [step])
    shutdown.request()
    worker.run_once("w1")
    assert calls == []


def test_extra_step_cut_calls_its_release_hook_and_reraises(
    db: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    released: list[str] = []

    def step(worker_id: str) -> int:
        raise shutdown.Interrupted

    monkeypatch.setattr(worker, "_extra_steps", [step])
    monkeypatch.setattr(worker, "_step_release", {step: lambda wid: released.append(wid)})
    with pytest.raises(shutdown.Interrupted):
        worker.run_once("w1")
    assert released == ["w1"]


def test_extra_step_without_release_hook_still_registers_as_before() -> None:
    def step(worker_id: str) -> int:
        return 0

    saved = list(worker._extra_steps)
    try:
        worker.add_step(step)  # 앱이 이미 등록한 꼴 그대로
        worker.add_step(step)
        assert worker._extra_steps.count(step) == 1 and step not in worker._step_release
    finally:
        worker._extra_steps[:] = saved


# --- JobRun ---

YEARLY = "0 0 1 1 *"  # 계획이 만드는 회차는 올해 1월 1일 것 하나 — 시험이 만드는 회차는 그 앞이다


def _job(body: Callable[[registry.JobContext], None], *, retries: int = 1) -> None:
    for_this_test(registry.JOBS.override({}, clear=True))
    registry.periodic("t.stop", cron=YEARLY, tz="UTC", scope="global", retries=retries)(body)


def _run_at(year: int, *, status: str | None = None, attempts: int = 0) -> JobRun:
    from datetime import UTC, datetime

    run = runner.create_run("t.stop", WHOLE, datetime(year, 1, 1, tzinfo=UTC))
    assert run is not None
    if status is not None:
        JobRun.objects.filter(pk=run.pk).update(
            status=status, attempts=attempts, locked_until=now() - timedelta(seconds=5)
        )
    return run


def _job_state(run: JobRun) -> tuple[str, int, str, bool]:
    row = JobRun.objects.get(pk=run.pk)
    when = "none" if row.locked_until is None else ("past" if row.locked_until < now() else "live")
    return row.status, row.attempts, when, row.started_at is not None


def _next_jobs() -> list[tuple[int, bool]]:
    return [(run.attempts, reclaimed) for run, reclaimed in runner.claim("next")]


@pytest.mark.django_db
def test_jobrun_requested_stop_gives_back_unstarted_runs() -> None:
    ran: list[str] = []

    def body(context: registry.JobContext) -> None:
        ran.append(str(context.scheduled_for.year))
        shutdown.request()  # 첫 회차가 도는 중에 종료 요청

    _job(body)
    first, second = _run_at(2024), _run_at(2025)

    runner.step("w1")

    assert ran == ["2024"]  # 다음 회차를 시작하지 않았다
    assert _job_state(first)[0] == "ok"
    assert _job_state(second) == ("pending", 0, "none", False)  # 시도 셈에서 빠졌다
    assert _next_jobs()[0] == (1, False)  # 바로 집힌다


@pytest.mark.django_db
def test_jobrun_cut_lapses_the_running_run_like_an_expired_lease() -> None:
    def body(context: registry.JobContext) -> None:
        raise shutdown.Interrupted

    _job(body)
    run = _run_at(2024)

    with pytest.raises(shutdown.Interrupted):
        runner.step("w1")

    # 본문에 들어갔다 — 시도는 셈에 들고 임대만 끝난다(`running`). 다시 집으면 임대 만료와 같다.
    assert _job_state(run) == ("running", 1, "past", True)
    assert _next_jobs()[0] == (2, True)


@pytest.mark.django_db
def test_jobrun_reclaimed_run_not_started_goes_back_as_before() -> None:
    def body(context: registry.JobContext) -> None:
        shutdown.request()

    _job(body)
    _run_at(2023)
    lapsed = _run_at(2024, status="running", attempts=1)  # 앞 워커가 죽은 회차

    runner.step("w1")

    assert _job_state(lapsed) == ("running", 1, "past", True)  # 집기 전 모습 그대로
    assert (2, True) in _next_jobs()


@pytest.mark.django_db
def test_jobrun_cut_during_result_write_waits_and_run_is_not_rerun(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ran: list[int] = []
    _job(lambda context: ran.append(1))
    run = _run_at(2024)
    real = runner.RUNS.transition

    def write_with_cut(*args: Any, **kwargs: Any) -> int:
        if args[2] == "ok":
            shutdown._cut()  # 끝 쓰기 도중에 알람
        return real(*args, **kwargs)

    monkeypatch.setattr(runner.RUNS, "transition", write_with_cut)

    with pytest.raises(shutdown.Interrupted):
        runner.step("w1")

    monkeypatch.undo()
    assert _job_state(run)[:2] == ("ok", 1)
    assert [a for a in _next_jobs() if a[1]] == []  # 끝난 회차는 다시 집히지 않는다
    assert ran == [1]


@pytest.mark.django_db
def test_jobrun_release_only_touches_my_lease() -> None:
    _job(lambda context: None)
    mine, taken, finished, waiting = _run_at(2021), _run_at(2022), _run_at(2023), _run_at(2024)
    claimed = {run.pk: run for run, _ in runner.claim("w1")}
    # taken: 남이 다시 집었다 · finished: 끝났다 · waiting: 부모가 하위를 만들고 임대를 풀었다
    JobRun.objects.filter(pk=taken.pk).update(attempts=claimed[taken.pk].attempts + 1)
    JobRun.objects.filter(pk=finished.pk).update(status="ok")
    JobRun.objects.filter(pk=waiting.pk).update(locked_until=None)

    changed = [
        runner.release(claimed[run.pk], reclaimed=False, started=False)
        for run in (mine, taken, finished, waiting)
    ]

    assert changed == [1, 0, 0, 0]
    assert _job_state(waiting)[:3] == ("running", 1, "none")  # 집계 대기는 그대로
