"""종료 신호(`core.shutdown`) — 워커가 새 일을 집지 않고, 도는 일을 끊어 놓아준다
(spec/modules/core.md 「종료 신호」). 입구마다(Outbox·JobRun·`add_step`) 놓아주기·끊기·
결과 기록과의 겹침을 본다.

실제 프로세스에 SIGTERM 을 보내는 시험은 `test_core_worker_stop_process.py`. 여기는 같은
프로세스에서 `Interrupted` 를 올려(알람이 하는 일) 행 상태를 본다 — DB 한 번, 대기 없음.
"""

from __future__ import annotations

import signal
import threading
import time
from collections.abc import Callable, Iterator
from datetime import timedelta
from typing import Any

import pytest
from django.db import transaction

from sandcorp_kit.core import lease, outbox, shutdown, worker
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


def test_shield_defers_the_cut_and_checkpoint_raises_it_once() -> None:
    with shutdown.shield():
        shutdown._deliver(plain=True, soft=True)  # 알람이 쓰기 도중에 울렸다 — 미룬다
        with shutdown.shield():
            shutdown._deliver(plain=True, soft=True)
        assert shutdown._state.pending
    # 나와도 저절로 올리지 않는다 — 앱 코드 직전의 체크포인트가 올린다
    with pytest.raises(shutdown.Interrupted):
        shutdown.checkpoint()
    shutdown.checkpoint()  # 이미 한 번 올렸다 — 더는 올리지 않는다


def test_shield_exit_does_not_raise_over_the_error_in_flight() -> None:
    with pytest.raises(ValueError), shutdown.shield():
        shutdown._deliver(plain=True, soft=True)
        raise ValueError


def test_checkpoint_does_not_raise_inside_a_shield_or_a_notify_zone() -> None:
    shutdown._state.pending = True
    with shutdown.shield():
        shutdown.checkpoint()
    shutdown.notify("t", shutdown.checkpoint)  # 알림 구간 안
    assert shutdown._state.pending  # 아직 미뤄 둔 채


def test_second_signal_cuts_at_once() -> None:
    shutdown._on_term(15, None)  # 첫 신호 — 요청만(알람은 `listen` 안에서만 건다)
    assert shutdown.requested()
    with pytest.raises(shutdown.Interrupted):
        shutdown._on_term(15, None)


def test_budget_keeps_a_reserve_for_cleanup() -> None:
    assert shutdown.STOP_AFTER + shutdown.RESERVE == shutdown.BUDGET == 10.0
    assert shutdown.GRACE + shutdown.RELEASE + shutdown.EXIT_ROOM == shutdown.RESERVE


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


def test_outbox_cut_during_result_write_keeps_the_result_and_spares_the_next_send(
    db: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    handler = _Handler()
    _rows(handler, "a", "b")
    real = outbox.OUTBOX.transition

    def write_with_cut(*args: Any, **kwargs: Any) -> int:
        if "finished_at" in kwargs:
            shutdown._deliver(plain=True, soft=False)  # 끝 쓰기 도중에 알람 — 쓰기를 끊지 않는다
        return real(*args, **kwargs)

    monkeypatch.setattr(outbox.OUTBOX, "transition", write_with_cut)

    with pytest.raises(shutdown.Interrupted):  # 미뤄 둔 끊김은 다음 보내기 직전에 올라온다
        worker.run_once("w1")

    monkeypatch.undo()
    row = Outbox.objects.get(idempotency_key="a")
    assert (row.status, row.attempts, row.finished_at is not None) == ("done", 1, True)
    assert _state("b") == ("pending", 0, False, True)  # 보내지 않은 행으로 놓였다
    assert handler.sent == ["a"]
    assert _claimable() == {"b": False}  # 끝난 a 는 다시 돌지 않는다


def test_outbox_pop_and_current_are_never_apart_when_the_cut_hits_lease_keep(
    db: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    handler = _Handler()
    _rows(handler, "a", "b")

    def cut_in_keep(*args: Any, **kwargs: Any) -> None:
        raise shutdown.Interrupted  # `left.pop` 뒤, 처리 시작 전

    monkeypatch.setattr(lease, "keep", cut_in_keep)
    with pytest.raises(shutdown.Interrupted):
        worker.run_once("w1")
    monkeypatch.undo()

    # 꺼낸 a 도 놓였다(잃지 않는다) — 보내지 않았으니 시도 셈에서 빠진다
    assert _state("a") == ("pending", 0, False, True)
    assert _state("b") == ("pending", 0, False, True)
    assert handler.sent == []


def _unknown_row(handler: _Handler, key: str) -> None:
    _rows(handler, key)
    Outbox.objects.filter(idempotency_key=key).update(
        status="sending", attempts=1, locked_until=now() - timedelta(seconds=5)
    )


def test_outbox_unknown_alert_survives_a_deferred_cut_and_is_not_dropped_silently(
    db: None, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    handler = _Handler()
    handler.lookup = lambda row: outbox.Seen.UNKNOWN  # type: ignore[method-assign]
    _unknown_row(handler, "a")
    alerts: list[str] = []
    monkeypatch.setattr(
        worker, "worker_needs_human", lambda msg, *, source: alerts.append(f"{source}:{msg}")
    )
    real = outbox.OUTBOX.transition

    def write_with_cut(*args: Any, **kwargs: Any) -> int:
        if "finished_at" in kwargs:
            shutdown._deliver(plain=True, soft=False)  # unknown 쓰기 도중에 알람
        return real(*args, **kwargs)

    monkeypatch.setattr(outbox.OUTBOX, "transition", write_with_cut)

    tally = worker.run_once("w1")  # 끊김은 미뤄졌다 — 알림도 집계도 잃지 않는다

    assert (tally.unknown, _state("a")[0]) == (1, "unknown")
    assert alerts == [f"outbox:{TOPIC}:재조회 불가"]


def test_outbox_unknown_alert_cut_at_the_cap_leaves_a_log_and_keeps_the_row(
    db: None, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    handler = _Handler()
    handler.lookup = lambda row: outbox.Seen.UNKNOWN  # type: ignore[method-assign]
    _unknown_row(handler, "a")

    def slow_receiver(msg: str, *, source: str) -> None:
        shutdown._deliver(plain=False, soft=True)  # 상한이 울렸다 — 수신자가 끝나지 않는다

    monkeypatch.setattr(worker, "worker_needs_human", slow_receiver)
    with caplog.at_level("WARNING", logger="sandcorp_kit.worker"):
        tally = worker.run_once("w1")  # 끊겨도 오르지 않는다 — 결과는 이미 커밋됐다

    assert (tally.unknown, _state("a")) == (1, ("unknown", 2, False, True))
    assert any("끝내지 못했다" in r.message and f"({TOPIC})" in r.message for r in caplog.records)
    assert _claimable() == {}  # 놓지도 다시 돌리지도 않는다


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
def test_jobrun_cut_during_result_write_keeps_the_result_and_spares_the_next_body(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ran: list[str] = []
    _job(lambda context: ran.append(str(context.scheduled_for.year)))
    first, second = _run_at(2024), _run_at(2025)
    real = runner.RUNS.transition

    def write_with_cut(*args: Any, **kwargs: Any) -> int:
        if args[2] == "ok":
            shutdown._deliver(plain=True, soft=False)  # 끝 쓰기 도중에 알람
        return real(*args, **kwargs)

    monkeypatch.setattr(runner.RUNS, "transition", write_with_cut)

    with pytest.raises(shutdown.Interrupted):  # 미뤄 둔 끊김은 다음 본문 직전에 올라온다
        runner.step("w1")

    monkeypatch.undo()
    assert ran == ["2024"]
    assert _job_state(first)[:2] == ("ok", 1)
    assert _job_state(second) == ("pending", 0, "none", False)  # 본문에 들어가지 않은 회차로 놓였다
    assert [a for a in _next_jobs() if a[1]] == []  # 끝난 회차는 다시 집히지 않는다


@pytest.mark.django_db
def test_jobrun_pop_and_current_are_never_apart_when_the_cut_hits_keep(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _job(lambda context: None)
    first, second = _run_at(2024), _run_at(2025)

    def cut_in_keep(rest: object) -> None:
        raise shutdown.Interrupted  # `left.pop` 뒤, 처리 시작 전

    monkeypatch.setattr(runner, "_keep", cut_in_keep)
    with pytest.raises(shutdown.Interrupted):
        runner.step("w1")
    monkeypatch.undo()

    # 꺼낸 회차도 놓였다(잃지 않는다) — 본문에 들어가지 않았으니 시도 셈에서 빠진다
    assert _job_state(first) == ("pending", 0, "none", False)
    assert _job_state(second) == ("pending", 0, "none", False)


@pytest.mark.django_db
def test_jobrun_failed_alert_cut_at_the_cap_keeps_the_state_and_logs_it(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def body(context: registry.JobContext) -> None:
        raise RuntimeError("boom")

    _job(body, retries=0)
    run = _run_at(2024)

    def slow_receiver(*args: Any, **kwargs: Any) -> None:
        shutdown._deliver(plain=False, soft=True)  # 상한이 울렸다

    monkeypatch.setattr(runner, "worker_report", slow_receiver)
    with caplog.at_level("WARNING", logger="sandcorp_kit.worker"):
        runner.step("w1")  # 오르지 않는다

    assert _job_state(run)[:2] == ("failed", 1)  # 결과는 그대로 — 놓지도 다시 돌리지도 않는다
    assert any("운영 알림" in r.message and "t.stop" in r.message for r in caplog.records)
    assert [a for a in _next_jobs() if a[1]] == []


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


# --- 신호 처리기·알림 구간 ---


def test_handler_and_wait_take_no_lock(monkeypatch: pytest.MonkeyPatch) -> None:
    """`Event.set()` 은 주 스레드가 그 잠금을 쥔 순간 신호가 오면 교착한다 — 잠금을 잡지 않는다."""

    def forbidden(*args: object) -> None:
        raise AssertionError("신호 처리기가 threading.Event 를 만졌다")

    for name in ("set", "wait", "is_set", "clear"):
        monkeypatch.setattr(threading.Event, name, forbidden)
    shutdown.request()
    assert shutdown.requested()
    assert shutdown.wait(0.01) is True


def test_wait_wakes_promptly_when_a_signal_handler_requests_stop() -> None:
    previous = signal.signal(signal.SIGALRM, lambda *_: shutdown.request())
    try:
        signal.setitimer(signal.ITIMER_REAL, 0.02)
        started = time.monotonic()
        assert shutdown.wait(30) is True  # 쉬는 중에 신호 — 30초를 기다리지 않는다
        assert time.monotonic() - started < 1.0
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


def test_listen_off_the_main_thread_installs_nothing_and_runs_as_before() -> None:
    before = {sig: signal.getsignal(sig) for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGALRM)}
    seen: dict[str, object] = {}

    def run() -> None:
        try:
            with shutdown.listen(0.1):
                seen["armed"] = shutdown._state.armed
                seen["requested"] = shutdown.requested()
        except BaseException as error:  # 예전엔 ValueError 로 죽었다
            seen["error"] = error

    thread = threading.Thread(target=run)
    thread.start()
    thread.join(5)

    assert seen == {"armed": False, "requested": False}
    assert {sig: signal.getsignal(sig) for sig in before} == before  # 처리기·알람을 건드리지 않았다


def test_notify_runs_the_callback_and_reports_it() -> None:
    called: list[int] = []
    assert shutdown.notify("t", lambda: called.append(1)) is True
    assert called == [1]


def test_notify_skips_and_logs_once_the_cap_has_passed(
    caplog: pytest.LogCaptureFixture,
) -> None:
    shutdown._state.stop = True
    shutdown._state.requested_at = time.monotonic() - 100  # 상한(GRACE)이 이미 지났다
    called: list[int] = []
    with caplog.at_level("WARNING", logger="sandcorp_kit.worker"):
        assert shutdown.notify("Outbox 7(t) 운영 알림", lambda: called.append(1)) is False
    assert called == []
    assert [r.message for r in caplog.records] == [
        "종료 중이라 부르지 못했다: Outbox 7(t) 운영 알림"
    ]


def test_notify_defers_the_plain_cut_but_a_forced_cut_ends_the_callback(
    caplog: pytest.LogCaptureFixture,
) -> None:
    steps: list[str] = []

    def receiver() -> None:
        shutdown._deliver(plain=True, soft=False)  # 끊기 시각 — 알림 구간은 미룬다
        steps.append("after-cut-time")
        shutdown._deliver(plain=False, soft=True)  # 상한 — 강제로 끊는다
        steps.append("unreachable")

    with caplog.at_level("WARNING", logger="sandcorp_kit.worker"):
        assert shutdown.notify("t", receiver) is False
    assert steps == ["after-cut-time"]
    assert shutdown._state.soft == 0  # 구간을 열어 둔 채 나가지 않는다
    assert any("끝내지 못했다: t" in r.message for r in caplog.records)


def test_notify_atomic_rolls_back_only_the_cut_write(db: None) -> None:
    for_this_test(outbox.HANDLERS.override({TOPIC: _Handler()}))

    def write_then_cut() -> None:
        outbox.enqueue(TOPIC, {}, idempotency_key="evt")
        shutdown._deliver(plain=False, soft=True)

    assert shutdown.notify("t", write_then_cut, atomic=True) is False
    assert not Outbox.objects.filter(idempotency_key="evt").exists()


@pytest.mark.django_db(transaction=True)
def test_committing_keeps_the_write_when_a_post_commit_hook_is_cut(
    caplog: pytest.LogCaptureFixture,
) -> None:
    for_this_test(outbox.HANDLERS.override({TOPIC: _Handler()}))
    ran: list[str] = []

    def slow_hook() -> None:
        shutdown._deliver(plain=True, soft=False)  # 커밋 뒤 구간 — 끊기 시각은 미룬다
        shutdown._deliver(plain=False, soft=True)  # 상한 — 강제로 끊는다
        ran.append("unreachable")

    with caplog.at_level("WARNING", logger="sandcorp_kit.worker"):
        with shutdown.committing("Outbox 1(t) 끝 상태"):
            outbox.enqueue(TOPIC, {}, idempotency_key="kept")
            transaction.on_commit(slow_hook)
        assert Outbox.objects.filter(idempotency_key="kept").exists()  # 커밋은 그대로

    assert ran == [] and shutdown._state.soft == 0
    assert any("커밋 뒤 콜백" in r.message for r in caplog.records)


@pytest.mark.django_db
def test_committing_rolls_back_a_cut_that_comes_before_the_commit() -> None:
    for_this_test(outbox.HANDLERS.override({TOPIC: _Handler()}))
    with pytest.raises(shutdown.Interrupted), shutdown.committing("t"):
        outbox.enqueue(TOPIC, {}, idempotency_key="rolled")
        raise shutdown.Interrupted
    assert not Outbox.objects.filter(idempotency_key="rolled").exists()
