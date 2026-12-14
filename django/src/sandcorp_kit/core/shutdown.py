"""워커의 종료 신호(spec/modules/core.md 「종료 신호」).

`kit_worker` 가 SIGTERM·SIGINT 를 받으면 ① 새 일을 집지 않고 ② 도는 일은 `STOP_AFTER` 초까지
기다린 뒤 끊고(`Interrupted`) ③ 놓아주고 ④ 종료 코드 0 으로 끝난다. 컨테이너의 PID 1 은 처리기를
걸지 않은 SIGTERM 을 무시하므로 처리기를 건다. 신호를 받은 때부터의 몫(`BUDGET` 10초):

| 단계 | 신호 뒤 | 일 |
|---|---|---|
| 끊기 | `STOP_AFTER` | 도는 일을 끊는다(`Interrupted`) |
| 상한 | `+ GRACE` | 기록한 결과의 알림·콜백(`notify`)은 여기까지 더 돈다 |
| 포기 | `+ RELEASE` | 놓아주기도 여기까지. 넘으면 포기하고 끝낸다(`Abandoned`) |
| 끝 | `BUDGET` | 인터프리터 종료 몫 1초 |

- `Interrupted` 는 `BaseException` 이다 — 처리기의 `except Exception` 이 삼켜 실패로 적지 못한다.
  일을 끊을 때 한 번만 올린다.
- `shield()` — **DB 상태 쓰기만** 감싼다. 이 안에서는 끊지 않고 미룬다. 앱 코드(알림·콜백)는
  넣지 않는다.
- `notify()`·`committing()` — 결과를 기록한 뒤의 알림·콜백 구간. 끊기는 `GRACE` 까지 미루고
  그때 강제로 끊는다. 끊기면 어느 일의 무슨 알림이 빠졌는지 로그에 남긴다(본문·비밀값 없음).
- `checkpoint()` — 미뤄 둔 끊김을 지금 올린다. 오래 걸릴 앱 코드를 부르기 직전에 둔다.
- 끊기는 SIGALRM(`ITIMER_REAL`) 로 한다 — 막힌 소켓 읽기·`sleep` 도 풀려 처리기가 불린다.
  SIGALRM 이 없는 판(Windows)·주 스레드가 아닌 곳은 끊지 않고 협조(`requested()`)만 한다.
- 신호 처리기는 잠금을 잡지 않는다(`threading.Event.set()` 은 주 스레드가 그 잠금을 쥔 순간에 신호가
  오면 교착한다) — 플래그 하나만 쓰고, `wait()` 가 짧게 끊어 플래그를 본다.
"""

from __future__ import annotations

import logging
import signal
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from types import FrameType, TracebackType
from typing import Final

from django.db import connections, transaction

log = logging.getLogger("sandcorp_kit.worker")

# 신호를 받은 때부터 프로세스가 사라질 때까지의 몫(`docker stop` 기본 10초, compose
# `stop_grace_period` 의 기본). 이 안에서 정리·놓아주기·인터프리터 종료를 마쳐야 한다.
BUDGET: Final = 10.0
# 끊은 뒤의 몫 = 알림·콜백 상한 + 놓아주기 상한 + 인터프리터 종료 여유.
GRACE: float = 1.0
RELEASE: float = 1.0
EXIT_ROOM: Final = 1.0
RESERVE: Final = 3.0  # GRACE + RELEASE + EXIT_ROOM
STOP_AFTER: Final = BUDGET - RESERVE

# `wait()` 가 플래그를 보는 간격 — 쉬는 중에 신호가 오면 이 안에 깬다.
_WAKE: Final = 0.05

_SIGNALS: Final = tuple(
    sig for sig in (getattr(signal, "SIGTERM", None), getattr(signal, "SIGINT", None)) if sig
)
_HAS_ALARM: Final = hasattr(signal, "SIGALRM") and hasattr(signal, "setitimer")


class Interrupted(BaseException):
    """도는 일을 끊는다. `except Exception` 에 잡히지 않는다."""


class Abandoned(BaseException):
    """놓아주기까지 합친 상한(`STOP_AFTER + GRACE + RELEASE`)을 넘겼다 — 하던 일을 버리고
    끝낸다. 못 놓은 행은 임대가 끝나는 때 다음 워커가 집는다. `kit_worker` 에서만 잡는다."""


class _State:
    def __init__(self) -> None:
        self.stop = False  # 종료 요청 — 처리기가 쓰는 유일한 플래그(잠금 없음)
        self.stop_after = STOP_AFTER
        self.requested_at = 0.0  # 요청한 때(단조 시계)
        self.armed = False  # 이 프로세스가 신호를 받아 끊기 알람을 걸 수 있다
        self.stage = 0  # 다음에 울릴 알람: 0 끊기 · 1 상한 · 2 포기
        self.depth = 0  # shield 중첩
        self.soft = 0  # 알림·콜백 구간 중첩
        self.pending = False  # shield·알림 구간 안에서 끊기 시각이 지났다
        self.cut = False  # Interrupted 를 이미 올렸다(한 번만)
        self.abandoned = False


_state = _State()


def reset() -> None:
    """상태를 처음으로(알람은 건드리지 않는다) — `listen` 이 들고 나갈 때, 시험이 부른다."""
    _state.__dict__.update(vars(_State()))


def requested() -> bool:
    """종료가 요청됐다 — 새 일을 집지 않는다."""
    return _state.stop


def abandoned() -> bool:
    """포기 상한을 넘겼다 — 놓아주기를 더 하지 않는다."""
    return _state.abandoned


def wait(seconds: float) -> bool:
    """`seconds` 쉬되 종료 요청이 오면 바로(`_WAKE` 안에) 깬다. 요청됐으면 참."""
    end = time.monotonic() + seconds
    while not _state.stop:
        left = end - time.monotonic()
        if left <= 0:
            return False
        time.sleep(min(left, _WAKE))
    return True


def _offsets() -> tuple[float, float, float]:
    cut = _state.stop_after
    return cut, cut + GRACE, cut + GRACE + RELEASE


def request() -> None:
    """종료를 요청한다(신호 처리기·시험이 부른다). 잠금을 잡지 않는다. 끊기 알람은 `listen()`
    안에서만 건다."""
    if _state.stop:
        return
    _state.requested_at = time.monotonic()
    _state.stop = True
    if _state.armed and _HAS_ALARM:
        _arm(0)


def _arm(stage: int) -> None:
    _state.stage = stage
    due = _state.requested_at + _offsets()[stage]
    signal.setitimer(signal.ITIMER_REAL, max(due - time.monotonic(), 0.001))


def _deliver(*, plain: bool, soft: bool) -> None:
    """끊기 시각이 됐다. 끊을 수 있는 곳이면 `Interrupted` 를 올리고, 아니면 미룬다. `plain` — 보통
    코드를 끊는다 · `soft` — 알림 구간을 끊는다. `shield`(DB 쓰기) 안은 끝나길 기다린다."""
    st = _state
    if st.cut:
        return
    if st.soft > 0:
        if not soft:
            st.pending = True
            return
    elif st.depth > 0:
        st.pending = True
        return
    elif not plain:
        return
    st.cut = True
    raise Interrupted


def _on_term(signum: int, frame: FrameType | None) -> None:
    if _state.stop:
        _deliver(plain=True, soft=True)  # 두 번째 신호 — 더 기다리지 않는다(DB 쓰기만 마치고)
    else:
        request()


def _on_alarm(signum: int, frame: FrameType | None) -> None:
    st = _state
    if not st.armed:
        return
    stage = st.stage
    if stage < 2:
        _arm(stage + 1)
        _deliver(plain=stage == 0, soft=stage == 1)
        return
    st.abandoned = True
    raise Abandoned


def acknowledge() -> None:
    """끊김을 받아 처리하기 시작한다 — 더는 끊지 않는다(포기 알람만 남는다)."""
    _state.cut = True
    _state.pending = False


def checkpoint() -> None:
    """미뤄 둔 끊김이 있으면 지금 올린다. 오래 걸릴 수 있는 앱 코드(처리기·작업 본문)를 부르기
    직전에 둔다 — 상태 쓰기 안에서 온 끊김이 그 코드를 끊기지 않은 채 돌리지 않게."""
    st = _state
    if st.pending and not st.cut and st.depth == 0 and st.soft == 0:
        st.pending = False
        st.cut = True
        raise Interrupted


class shield:
    """이 안에서는 끊지 않는다(중첩 가능) — DB 상태 쓰기·커밋만 감싼다. 끊김은 미뤄 두고
    `checkpoint()` 가 올린다. 앱 코드(알림·콜백)는 넣지 않는다."""

    def __enter__(self) -> None:
        _state.depth += 1

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        _state.depth -= 1


def _past_grace() -> bool:
    return time.monotonic() >= _state.requested_at + _offsets()[1]


def notify(what: str, fn: Callable[[], object], *, atomic: bool = False) -> bool:
    """결과를 이미 기록한 뒤의 곁가지(알림 수신자·`failed` 콜백·사건 내기)를 부른다. 끊기
    시각이 지나도 `GRACE` 까지는 더 돌고, 그때 강제로 끊는다. 끊겼거나 상한이 이미 지나 부르지
    못했으면 거짓 — `what`(어느 일의 무슨 알림인지, 본문·비밀값 없음)을 로그에 남긴다. 기록한
    결과는 건드리지 않는다. `atomic` 이면 세이브포인트 안에서 불러, 끊겼을 때 그 쓰기만 되돌린다."""
    st = _state
    if st.cut or (st.stop and _past_grace()):
        log.warning("종료 중이라 부르지 못했다: %s", what)
        return False
    st.soft += 1
    try:
        if atomic:
            with transaction.atomic():
                fn()
        else:
            fn()
        return True
    except Interrupted:
        log.warning("종료 상한에 끊겨 끝내지 못했다: %s", what)
        return False
    finally:
        st.soft -= 1


class _Zone:
    """`committing` 의 커밋 뒤 구간 — 커밋이 끝난 첫 순간에 열린다."""

    def __init__(self) -> None:
        self.open = False
        self.done = False

    def enter(self) -> None:
        if not self.done:  # 바깥 트랜잭션이 늦게 커밋해 이미 지난 뒤면 열지 않는다
            self.open = True
            _state.soft += 1

    def leave(self) -> None:
        self.done = True
        if self.open:
            self.open = False
            _state.soft -= 1


@contextmanager
def committing(what: str) -> Iterator[None]:
    """결과 한 건의 상태 쓰기와 그 커밋. 쓰기·커밋은 끊지 않고(`shield`), 커밋이 끝난 **뒤**의
    `on_commit` 콜백은 알림 구간처럼 `GRACE` 까지만 돈다 — 끊기면 쓰기는 이미 커밋됐으니 그대로 두고
    `what` 을 로그에 남긴다. 커밋 전에 오는 끊김은 그대로 올라간다(쓰기가 되돌아간다)."""
    zone = _Zone()
    with shield():
        try:
            with transaction.atomic():
                transaction.on_commit(zone.enter)
                yield
        except Interrupted:
            if not zone.open:
                raise
            log.warning("종료 상한에 끊겨 커밋 뒤 콜백을 마치지 못했다: %s", what)
        finally:
            zone.leave()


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
    나가면 처리기·알람을 되돌리고 상태를 비운다. 주 스레드에서만 건다 — 아니면 처리기·알람 없이
    전처럼 돈다(신호로 멈추지 않는다)."""
    reset()
    _state.stop_after = stop_after
    previous: dict[int, object] = {}
    try:
        if threading.current_thread() is not threading.main_thread():
            raise ValueError("주 스레드가 아니다")
        for sig in _SIGNALS:
            previous[sig] = signal.signal(sig, _on_term)
        if _HAS_ALARM:
            previous[signal.SIGALRM] = signal.signal(signal.SIGALRM, _on_alarm)
        _state.armed = True
    except ValueError:  # 주 스레드가 아니다(`signal.signal` 도 거부한다)
        log.warning("주 스레드가 아니라 종료 신호 처리기를 걸지 않았다 — 신호로 멈추지 않는다")
    try:
        yield
    finally:
        _state.armed = False  # 늦게 도착한 알람이 일을 끊지 않게 먼저 끈다
        if _HAS_ALARM and previous:
            signal.setitimer(signal.ITIMER_REAL, 0)
        for sig, handler in previous.items():
            signal.signal(sig, handler)  # type: ignore[arg-type]
        reset()
