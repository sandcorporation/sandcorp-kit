"""워커의 종료 신호(spec/modules/core.md 「종료 신호」).

`kit_worker` 가 SIGTERM·SIGINT 를 받으면 ① 새 일을 집지 않고 ② 도는 일은 `STOP_AFTER` 초까지
기다린 뒤 끊고(`Interrupted`) ③ 놓아주고 ④ 종료 코드 0 으로 끝난다. 컨테이너의 PID 1 은 처리기를
걸지 않은 SIGTERM 을 무시하므로 처리기를 건다.

- `Interrupted` 는 `BaseException` 이다 — 처리기의 `except Exception` 이 삼켜 실패로 적지 못한다.
  일을 끊을 때 한 번만 올린다.
- `shield()` — 이 안에서는 끊지 않고 미룬다(결과 기록·집기·놓아주기의 DB 쓰기). 바깥으로 나오는
  자리에서 미룬 끊김을 올린다.
- 끊기는 SIGALRM(`ITIMER_REAL`) 로 한다 — 막힌 소켓 읽기·`sleep` 도 풀려 처리기가 불린다. SIGALRM 이
  없는 판(Windows)은 끊지 않고 협조(`requested()`)만 한다.
"""

from __future__ import annotations

import logging
import signal
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from types import FrameType, TracebackType
from typing import Final

from django.db import connections

log = logging.getLogger("sandcorp_kit.worker")

# 신호를 받은 때부터 프로세스가 사라질 때까지의 몫(`docker stop` 기본 10초, compose
# `stop_grace_period` 의 기본). 이 안에서 정리·놓아주기·인터프리터 종료를 마쳐야 한다.
BUDGET: Final = 10.0
# 일을 끊고 난 뒤의 몫 — 끊긴 연결을 닫고 새로 열어 놓아주기(조건부 UPDATE 몇 건)를 쓰고,
# 인터프리터가 끝나는 데 넉넉한 여유. 이 몫을 남기고 신호 뒤 `STOP_AFTER` 초에 도는 일을 끊는다.
RESERVE: Final = 3.0
STOP_AFTER: Final = BUDGET - RESERVE

_SIGNALS: Final = tuple(
    sig for sig in (getattr(signal, "SIGTERM", None), getattr(signal, "SIGINT", None)) if sig
)
_HAS_ALARM: Final = hasattr(signal, "SIGALRM") and hasattr(signal, "setitimer")


class Interrupted(BaseException):
    """도는 일을 끊는다. `except Exception` 에 잡히지 않는다."""


class _State:
    def __init__(self) -> None:
        self.stop = threading.Event()
        self.stop_after = STOP_AFTER
        self.armed = False  # 이 프로세스가 신호를 받아 끊기 알람을 걸 수 있다
        self.depth = 0  # shield 중첩
        self.pending = False  # shield 안에서 끊기 시각이 지났다
        self.cut = False  # Interrupted 를 이미 올렸다(한 번만)


_state = _State()


def reset() -> None:
    """상태를 처음으로(알람은 건드리지 않는다) — `listen` 이 들고 나갈 때, 시험이 부른다."""
    _state.__dict__.update(vars(_State()))


def requested() -> bool:
    """종료가 요청됐다 — 새 일을 집지 않는다."""
    return _state.stop.is_set()


def wait(seconds: float) -> bool:
    """`seconds` 쉬되 종료 요청이 오면 바로 깬다. 요청됐으면 참."""
    return _state.stop.wait(seconds)


def request() -> None:
    """종료를 요청한다(신호 처리기·시험이 부른다). 끊기 알람은 `listen()` 안에서만 건다."""
    if _state.stop.is_set():
        return
    _state.stop.set()
    if _state.armed and _HAS_ALARM:
        signal.setitimer(signal.ITIMER_REAL, max(_state.stop_after, 0.001))


def _cut() -> None:
    if _state.cut:
        return
    if _state.depth > 0:
        _state.pending = True
        return
    _state.cut = True
    raise Interrupted


def _on_term(signum: int, frame: FrameType | None) -> None:
    if _state.stop.is_set():
        _cut()  # 두 번째 신호 — 더 기다리지 않는다
    else:
        request()


def _on_alarm(signum: int, frame: FrameType | None) -> None:
    _cut()


def acknowledge() -> None:
    """끊김을 받아 처리하기 시작한다 — 더는 끊지 않고 알람도 끈다."""
    _state.cut = True
    _state.pending = False
    if _state.armed and _HAS_ALARM:
        signal.setitimer(signal.ITIMER_REAL, 0)


class shield:
    """이 안에서는 끊지 않는다(중첩 가능). 바깥으로 나올 때 미룬 끊김이 있으면 올린다.
    안에서 예외가 나는 중이면 그 예외를 덮지 않는다."""

    def __enter__(self) -> None:
        _state.depth += 1

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        _state.depth -= 1
        if exc_type is None and _state.depth == 0 and _state.pending and not _state.cut:
            _state.pending = False
            _state.cut = True
            raise Interrupted


def reset_connections() -> None:
    """끊긴 뒤 DB 연결을 닫는다 — 질의 도중에 끊겼으면 연결 상태를 믿을 수 없다. 이어지는 쓰기는
    새 연결로 한다. 트랜잭션 안(시험의 롤백 틀 등)인 연결은 건드리지 않는다."""
    for connection in connections.all(initialized_only=True):
        if connection.in_atomic_block:
            continue
        try:
            connection.close()
        except Exception:  # 이미 깨진 연결 — 새로 열 때 다시 만든다
            log.warning("끊긴 뒤 DB 연결을 닫지 못했다", exc_info=True)
            connection.connection = None  # check_tenancy: allow — 쿼리를 쓰지 않고 연결을 비운다


@contextmanager
def listen(stop_after: float = STOP_AFTER) -> Iterator[None]:
    """SIGTERM·SIGINT 처리기를 걸고, 신호 뒤 `stop_after` 초에 도는 일을 끊는 알람을 둔다.
    나가면 처리기·알람을 되돌리고 상태를 비운다. 주 스레드에서만 건다."""
    reset()
    _state.stop_after = stop_after
    previous: dict[int, object] = {sig: signal.signal(sig, _on_term) for sig in _SIGNALS}
    if _HAS_ALARM:
        previous[signal.SIGALRM] = signal.signal(signal.SIGALRM, _on_alarm)
    _state.armed = True
    try:
        yield
    finally:
        _state.armed = False
        if _HAS_ALARM:
            signal.setitimer(signal.ITIMER_REAL, 0)
        for sig, handler in previous.items():
            signal.signal(sig, handler)  # type: ignore[arg-type]
        reset()
