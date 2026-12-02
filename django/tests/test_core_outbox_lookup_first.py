"""`Outbox.lookup_first` 표지의 입구 — 행이 `sending` 을 떠나는 모든 길.

spec/modules/core.md 「처리기」.

규칙: 앞 시도의 결과(보냈는지)를 아직 모르는 채 행이 `sending` 을 떠나면 표지를 켠다. 결과를
알면(보내지 않았음·닿았음·사람 확인 몫) 끈다. 재큐(`requeue`)는 표지를 그대로 둔다 — 그래서
`dead` 로 끝난 행을 다시 돌려도 다음 집기가 `lookup` 부터 한다(E1 #80).

| 길 | 표지 |
|---|---|
| 재조회 예외 → `retry`(`pending`) | 켬 |
| 재조회 예외, 마지막 시도 → `give_up`(`dead`) | 켬 |
| 처리기 밖 예외(`_scope`·`renew`·`handler_for`·끝 쓰기) → 바깥 `_retry` | 결과를 모르면 켬 |
| 다시 집힌 행인데 처리기 없음 → `give_up` | 켬 |
| `send` 예외(`Transient`) → `retry`·다 차면 `give_up` | 끔 |
| `send` 예외(`Rejected` 등) → `give_up` | 끔 |
| `NeedsHuman`·재조회 `unknown` → `uncertain` | 끔 — 사람이 확인하고 재큐하면 보낸다 |
| `finish`(`done`) | 끔 |
| 재큐 `dead`·`unknown` → `pending` | 그대로 |
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import pytest

from sandcorp_kit.core import lease, outbox, worker
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import NeedsHuman, Rejected, Transient
from sandcorp_kit.core.models import Outbox, Tenant
from sandcorp_kit.core.signals import kit_ops_alert

START = datetime(2026, 3, 2, 9, 0, tzinfo=UTC)
TOPIC = "test.lookup-first"

pytestmark = pytest.mark.django_db


@dataclass
class _Handler:
    """`lookups`·`sends` — 차례대로 낼 결과(예외면 올린다). 다 쓰면 `not_found`·정상."""

    lookups: list[outbox.Seen | BaseException] = field(default_factory=list)
    sends: list[BaseException | None] = field(default_factory=list)
    lookup_calls: int = 0
    send_calls: int = 0

    def lookup(self, row: Outbox) -> outbox.Seen:
        self.lookup_calls += 1
        seen = self.lookups.pop(0) if self.lookups else outbox.Seen.NOT_FOUND
        if isinstance(seen, BaseException):
            raise seen
        return seen

    def send(self, row: Outbox) -> None:
        self.send_calls += 1
        error = self.sends.pop(0) if self.sends else None
        if error is not None:
            raise error

    def failed(self, row: Outbox, error: str) -> None:
        pass


@pytest.fixture
def clock() -> Iterator[FixedClock]:
    with use_clock(FixedClock(START)) as value:
        assert isinstance(value, FixedClock)
        yield value


@pytest.fixture
def handler() -> Iterator[_Handler]:
    value = _Handler()
    with outbox.HANDLERS.override({TOPIC: value}):
        yield value


def _enqueue(**fields: object) -> Outbox:
    tenant = Tenant.objects.create(slug="hanbit", name="한빛")
    with with_tenant(tenant):
        row = outbox.enqueue(TOPIC, {"n": 1}, idempotency_key="k1")
    if fields:
        Outbox.objects.filter(pk=row.pk).update(**fields)
    row.refresh_from_db()
    return row


def _reclaimable(attempts: int = 1) -> Outbox:
    """임대가 끝난 `sending` 행 — 앞 워커가 보내다 죽었다."""
    return _enqueue(
        status=Outbox.Status.SENDING,
        attempts=attempts,
        locked_until=START - timedelta(seconds=1),
    )


def _next_turn(clock: FixedClock) -> None:
    clock.advance(24 * 3600)
    worker.run_once("w1")


def _state(row: Outbox) -> tuple[str, bool]:
    row.refresh_from_db()
    return row.status, row.lookup_first


# --- 재조회 예외 ---


def test_lookup_raises_keeps_mark_on_retry(clock: FixedClock, handler: _Handler) -> None:
    row = _reclaimable()
    handler.lookups = [RuntimeError("조회 실패"), outbox.Seen.DONE]
    worker.run_once("w1")
    assert _state(row) == (Outbox.Status.PENDING, True)
    _next_turn(clock)
    assert (handler.lookup_calls, handler.send_calls) == (2, 0)
    assert _state(row) == (Outbox.Status.DONE, False)


def test_lookup_raises_on_last_attempt_dead_keeps_mark_through_requeue(
    clock: FixedClock, handler: _Handler
) -> None:
    row = _reclaimable(attempts=outbox.MAX_ATTEMPTS - 1)
    handler.lookups = [RuntimeError("조회 실패"), outbox.Seen.DONE]
    worker.run_once("w1")
    assert _state(row) == (Outbox.Status.DEAD, True)
    outbox.requeue(row.pk, actor="ops")
    assert _state(row) == (Outbox.Status.PENDING, True)
    _next_turn(clock)
    assert (handler.lookup_calls, handler.send_calls) == (2, 0)
    assert _state(row) == (Outbox.Status.DONE, False)


# --- 처리기 밖 예상 밖 예외(바깥 except) ---


def test_scope_error_before_lookup_keeps_mark(
    clock: FixedClock, handler: _Handler, monkeypatch: pytest.MonkeyPatch
) -> None:
    row = _reclaimable()
    calls: list[int] = []

    original: Callable[[Outbox], AbstractContextManager[None]] = worker._scope

    def scope(r: Outbox) -> AbstractContextManager[None]:
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("문맥 실패")
        return original(r)

    monkeypatch.setattr(worker, "_scope", scope)
    handler.lookups = [outbox.Seen.DONE]
    worker.run_once("w1")
    assert _state(row) == (Outbox.Status.PENDING, True)
    assert (handler.lookup_calls, handler.send_calls) == (0, 0)
    _next_turn(clock)
    assert (handler.lookup_calls, handler.send_calls) == (1, 0)
    assert _state(row) == (Outbox.Status.DONE, False)


def test_renew_error_on_reclaimed_row_keeps_mark(
    clock: FixedClock, handler: _Handler, monkeypatch: pytest.MonkeyPatch
) -> None:
    row = _reclaimable()
    original = lease.renew
    calls: list[int] = []

    def renew(*args: object, **kwargs: object) -> object:
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("연장 실패")
        return original(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(lease, "renew", renew)
    handler.lookups = [outbox.Seen.DONE]
    worker.run_once("w1")
    assert _state(row) == (Outbox.Status.PENDING, True)
    _next_turn(clock)
    assert (handler.lookup_calls, handler.send_calls) == (1, 0)


def test_finish_error_after_send_keeps_mark(
    clock: FixedClock, handler: _Handler, monkeypatch: pytest.MonkeyPatch
) -> None:
    """보낸 뒤 끝 쓰기가 터지면 보냈는지 모르는 채 대기로 간다 — 다음 집기는 `lookup` 부터."""
    row = _enqueue()
    calls: list[int] = []

    original = worker._finish

    def finish(*args: object, **kwargs: object) -> bool:
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("끝 쓰기 실패")
        return original(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(worker, "_finish", finish)
    handler.lookups = [outbox.Seen.DONE]
    worker.run_once("w1")
    assert handler.send_calls == 1
    assert _state(row) == (Outbox.Status.PENDING, True)
    _next_turn(clock)
    assert (handler.lookup_calls, handler.send_calls) == (1, 1)
    assert _state(row) == (Outbox.Status.DONE, False)


def test_error_before_send_on_fresh_row_leaves_mark_off(
    clock: FixedClock, handler: _Handler, monkeypatch: pytest.MonkeyPatch
) -> None:
    """새 행이 `send` 전에 터지면 보낸 적이 없다 — 표지 없이 다시 보낸다."""
    row = _enqueue()
    original = outbox.handler_for
    calls: list[int] = []

    def handler_for(topic: str) -> object:
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("처리기 찾기 실패")
        return original(topic)

    monkeypatch.setattr(outbox, "handler_for", handler_for)
    worker.run_once("w1")
    assert _state(row) == (Outbox.Status.PENDING, False)
    _next_turn(clock)
    assert (handler.lookup_calls, handler.send_calls) == (0, 1)


# --- 처리기 없음 ---


def test_reclaimed_row_without_handler_dead_keeps_mark_through_requeue(
    clock: FixedClock, handler: _Handler
) -> None:
    row = _reclaimable()
    with outbox.HANDLERS.override({}, clear=True):  # 처리기 없음
        worker.run_once("w1")
    assert _state(row) == (Outbox.Status.DEAD, True)
    outbox.requeue(row.pk, actor="ops")
    handler.lookups = [outbox.Seen.DONE]
    _next_turn(clock)
    assert (handler.lookup_calls, handler.send_calls) == (1, 0)


# --- send 예외: 보내지 않았음을 안다 ---


@pytest.mark.parametrize(
    ("attempts", "status"),
    [(1, Outbox.Status.PENDING), (outbox.MAX_ATTEMPTS - 1, Outbox.Status.DEAD)],
    ids=["retry", "dead"],
)
def test_send_transient_after_not_found_clears_mark(
    clock: FixedClock, handler: _Handler, attempts: int, status: str
) -> None:
    row = _enqueue(lookup_first=True, attempts=attempts)
    handler.lookups = [outbox.Seen.NOT_FOUND]
    handler.sends = [Transient("일시")]
    worker.run_once("w1")
    assert _state(row) == (status, False)


def test_send_rejected_dead_clears_mark_then_requeue_sends(
    clock: FixedClock, handler: _Handler
) -> None:
    row = _enqueue(lookup_first=True)
    handler.sends = [Rejected("거부")]
    worker.run_once("w1")
    assert _state(row) == (Outbox.Status.DEAD, False)
    outbox.requeue(row.pk, actor="ops")
    _next_turn(clock)
    assert (handler.lookup_calls, handler.send_calls) == (1, 2)
    assert _state(row) == (Outbox.Status.DONE, False)


# --- unknown: 사람 확인 몫 ---


def test_lookup_unknown_clears_mark_so_requeue_sends(clock: FixedClock, handler: _Handler) -> None:
    row = _enqueue(lookup_first=True)
    handler.lookups = [outbox.Seen.UNKNOWN]
    worker.run_once("w1")
    assert _state(row) == (Outbox.Status.UNKNOWN, False)
    outbox.requeue(row.pk, actor="ops")
    _next_turn(clock)
    assert (handler.lookup_calls, handler.send_calls) == (1, 1)


def test_lookup_unknown_raises_ops_alert(clock: FixedClock, handler: _Handler) -> None:
    """재조회 불가 `unknown` 도 `NeedsHuman` 처럼 운영 알림 — 사람이 확인할 행이다."""
    seen: list[str] = []

    def receiver(sender: object, boundary: str, **_: object) -> None:
        seen.append(boundary)

    kit_ops_alert.connect(receiver, weak=False)
    try:
        _enqueue(lookup_first=True)
        handler.lookups = [outbox.Seen.UNKNOWN]
        worker.run_once("w1")
    finally:
        kit_ops_alert.disconnect(receiver)
    assert seen == ["worker outbox:test.lookup-first"]


def test_send_needs_human_clears_mark(clock: FixedClock, handler: _Handler) -> None:
    row = _enqueue(lookup_first=True)
    handler.sends = [NeedsHuman("보냈는지 모름")]
    worker.run_once("w1")
    assert _state(row) == (Outbox.Status.UNKNOWN, False)


# --- done·재큐 ---


def test_done_clears_mark(clock: FixedClock, handler: _Handler) -> None:
    row = _enqueue(lookup_first=True)
    handler.lookups = [outbox.Seen.DONE]
    worker.run_once("w1")
    assert _state(row) == (Outbox.Status.DONE, False)


@pytest.mark.parametrize("status", [Outbox.Status.DEAD, Outbox.Status.UNKNOWN])
@pytest.mark.parametrize("mark", [True, False])
def test_requeue_keeps_mark(handler: _Handler, status: str, mark: bool) -> None:
    row = _enqueue(status=status, attempts=3, lookup_first=mark)
    outbox.requeue(row.pk, actor="ops")
    assert _state(row) == (Outbox.Status.PENDING, mark)
