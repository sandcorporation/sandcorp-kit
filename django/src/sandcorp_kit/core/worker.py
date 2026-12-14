"""`kit_worker` 본체(spec/modules/core.md 「워커」).

한 바퀴(`run_once`): 처리할 행을 `SELECT … FOR UPDATE SKIP LOCKED` 로 집어 임대를 걸고
`sending` 으로 커밋한다 → 행마다 처리기를 부른다 → 결과를 기록한다. Redis·Celery 없이 DB 만.
"""

from __future__ import annotations

import logging
import os
import socket
from collections.abc import Callable, Iterator
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, field
from datetime import timedelta

from django.db import transaction
from django.db.models import F, Q

from sandcorp_kit.core import lease, outbox, shutdown
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import (
    worker_gave_up,
    worker_needs_human,
    worker_outcome,
    worker_report,
)
from sandcorp_kit.core.models import Outbox, WorkerHeartbeat
from sandcorp_kit.core.ops import ops_scope
from sandcorp_kit.core.outbox import OUTBOX

log = logging.getLogger("sandcorp_kit.worker")
ops = logging.getLogger("sandcorp_kit.ops")

HEARTBEAT_EVERY = timedelta(seconds=30)
BATCH = 20

# 한 바퀴의 다른 일거리(예: jobs). 워커가 Outbox 뒤에 부른다. 처리한 건수를 돌려준다.
_extra_steps: list[Callable[[str], int]] = []
# 일거리가 종료 신호로 끊길 때 자기가 집어 둔 행을 놓아주는 함수(선택).
_step_release: dict[Callable[[str], int], Callable[[str], object]] = {}


def add_step(step: Callable[[str], int], *, release: Callable[[str], object] | None = None) -> None:
    """`release(worker_id)` — 종료 신호로 `step` 이 끊겼을 때 불린다. 집어 둔 행이 있으면 그 임대를
    놓아준다(없으면 생략: 임대가 끝나는 때 다음 워커가 집는다). 종료가 요청되면 `step` 은 더 불리지
    않고, 도는 중이면 `shutdown.requested()` 를 보고 스스로 멈추거나 시간이 되어 끊긴다."""
    if step not in _extra_steps:
        _extra_steps.append(step)
    if release is not None:
        _step_release[step] = release


def default_worker_id() -> str:
    return f"{socket.gethostname()}:{os.getpid()}"


@dataclass(slots=True)
class Tally:
    done: int = 0
    retried: int = 0
    dead: int = 0
    unknown: int = 0
    steps: int = 0
    rows: list[str] = field(default_factory=list)


@dataclass(slots=True)
class _Try:
    """한 행의 이번 시도. `unsure` — 이 행이 지금 `sending` 을 떠나면 앞(또는 이번) 시도의 결과를
    모른다: 다시 집힌 행이 아직 재조회로 결과를 정하지 못했거나, 이번에 `send` 를 불렀다.
    `sent` — 이번에 `send` 를 불렀다(그 시도는 셈에 든다)."""

    unsure: bool
    sent: bool = False  # `send` 를 불렀다 — 이번 시도가 밖으로 나갔을 수 있다


def beat(worker_id: str) -> None:
    WorkerHeartbeat.objects.update_or_create(worker_id=worker_id, defaults={"at": now()})


def claim(worker_id: str, limit: int = BATCH) -> list[tuple[Outbox, bool]]:
    """처리할 행을 집는다. (행, 다시 집힘 여부) — 다시 집힌 행은 앞 시도가 닿았을 수 있다."""
    at = now()
    ready = Q(status=Outbox.Status.PENDING, due_at__lte=at) | lease.expired(
        Outbox.Status.SENDING, at
    )
    with transaction.atomic():
        rows = list(
            Outbox.objects.select_for_update(skip_locked=True)
            .filter(ready)
            .order_by("due_at", "id")[:limit]
        )
        claimed = []
        for row in rows:
            # 임대가 끝난 sending, 또는 앞 재조회가 실패해 재시도 대기 중인 행 — lookup 부터.
            reclaimed = row.status == Outbox.Status.SENDING or row.lookup_first
            fields = {"locked_until": at + outbox.LEASE, "attempts": row.attempts + 1}
            guard = Q(status=row.status, attempts=row.attempts)
            if OUTBOX.transition(Outbox.objects, row.pk, "pick", guard=guard, **fields):
                OUTBOX.mirror(row, "pick", **fields)
                claimed.append((row, reclaimed))
    return claimed


def run_once(worker_id: str | None = None) -> Tally:
    """한 바퀴. 처리한 행 수를 센다. 종료가 요청되면 새로 집지 않고, 집어 둔 행 가운데 시작하지 않은
    것은 놓아준다. 시간이 되어 끊기면(`Interrupted`) 도는 행도 놓아주고 그대로 올린다."""
    worker_id = worker_id or default_worker_id()
    tally = Tally()
    left: list[tuple[Outbox, bool]] = []
    current: tuple[Outbox, _Try] | None = None
    stopping = False
    try:
        if shutdown.requested():
            return tally
        with shutdown.shield():
            left = claim(worker_id)
        while left and not shutdown.requested():
            with (
                shutdown.shield()
            ):  # 꺼낸 행은 left 에서 빠지는 순간 current 에 든다 — 그 사이엔 안 끊는다
                row, reclaimed = left.pop(0)
                attempt = _Try(unsure=reclaimed)
                current = (row, attempt)
            tally.rows.append(row.pk)
            # 아직 차례가 오지 않은 행의 임대를 이어 준다 — 앞 행이 오래 걸려도 남에게 안 넘어가게.
            lease.keep(Outbox.objects, ((r.pk, _mark(r), outbox.LEASE) for r, _ in left))
            try:
                _process(row, attempt, tally)
            except Exception as error:  # 처리기의 예상 밖 예외 — 그 행만 재시도, 묶음은 계속
                log.exception("Outbox %s(%s): 처리기 예외", row.pk, row.topic)
                with _scope(row):
                    retried = _retry(
                        row,
                        outbox.handler_for(row.topic),
                        f"{type(error).__name__}: {error}",
                        lookup_first=attempt.unsure,
                    )
                    _count(tally, retried)
            current = None
        for step in list(_extra_steps):
            if shutdown.requested():
                break
            try:
                shutdown.checkpoint()
                tally.steps += step(worker_id)
            except shutdown.Interrupted:
                _release_step(step, worker_id)
                raise
    except shutdown.Interrupted:
        stopping = True
        shutdown.acknowledge()
        shutdown.reset_connections()  # 질의 도중에 끊겼을 수 있다 — 놓아주기는 새 연결로
        raise
    finally:
        # 종료로 멈출 때만 놓아준다 — 그 밖의 예외는 임대 만료가 맡는다(종료 요청 없는 동작 그대로)
        if (stopping or shutdown.requested()) and (left or current is not None):
            _hand_back(left, current)
    return tally


def _release_step(step: Callable[[str], int], worker_id: str) -> None:
    hook = _step_release.get(step)
    if hook is None:
        return
    shutdown.acknowledge()
    shutdown.reset_connections()
    try:
        hook(worker_id)  # 앱 코드 — 이미 끊김을 받았다. 포기 상한만 걸린다
    except Exception:
        log.exception(
            "일거리 %s: 종료 신호 때 임대를 놓아주지 못했다", getattr(step, "__name__", step)
        )


def _hand_back(left: list[tuple[Outbox, bool]], current: tuple[Outbox, _Try] | None) -> None:
    """종료로 멈추며 집어 둔 행을 놓아준다 — 도는 중이던 행과 시작하지 않은 행. 이미 끊김을 받았으니
    더는 끊기지 않고, 포기 상한(`Abandoned`)만 걸린다. 실패해도 종료를 막지 않는다(임대가 끝나면
    다음 워커가 집는다)."""
    shutdown.acknowledge()
    if shutdown.abandoned():
        return
    try:
        if current is not None:
            row, attempt = current
            release(row, unsure=attempt.unsure, sent=attempt.sent)
        for row, reclaimed in left:
            release(row, unsure=reclaimed, sent=False)
    except Exception:
        log.exception(
            "Outbox: 종료 신호 때 집어 둔 행을 놓아주지 못했다 — 임대가 끝나면 다시 집힌다"
        )


def release(row: Outbox, *, unsure: bool, sent: bool) -> int:
    """종료 신호로 이 행의 임대를 놓아준다 — 내가 아직 임대한 행(`status=sending AND
    attempts=<집을 때 값>`)만 바꾸는 한 번의 조건부 UPDATE. 그 사이 남이 집었거나 끝난 행은 건드리지
    않는다. 바뀐 행 수.

    - `sent` 가 아니면 시도를 셈에서 뺀다(`attempts - 1`). `send` 를 부르지 않았다.
    - `unsure` 면 `lookup_first` 를 켠다 — 앞(또는 이번) 시도가 밖으로 나갔을 수 있으니 다음 집기는
      `lookup` 부터 한다(결과 모름 규칙, 「`lookup_first` 는 행이 `sending` 을 떠나는 모든 길에서…」
      — spec/modules/core.md).
      `unsure` 가 아니면 행의 값 그대로(꺼짐)다.
    - `pending` 으로 돌리고 임대를 비운다. `due_at` 은 이미 지났으니 그대로 둔다 — 바로 집힌다."""
    fields: dict[str, object] = {"locked_until": None, "lookup_first": unsure}
    if not sent:
        fields["attempts"] = F("attempts") - 1
    return OUTBOX.transition(Outbox.objects, row.pk, "release", guard=_mark(row), **fields)


@contextmanager
def _scope(row: Outbox) -> Iterator[None]:
    """테넌트 문맥 + 운영 설정 스냅숏(`ops_scope`) — 행 하나마다 새로."""
    with ops_scope(), nullcontext() if row.tenant is None else with_tenant(row.tenant):
        yield


def _process(row: Outbox, attempt: _Try, tally: Tally) -> None:
    # 보내기(·재조회) 직전에 임대를 다시 확인하고 늘린다. 이미 끝났으면 손대지 않는다 — 남이 다시
    # 집었을 수 있고, 아니면 만료 회수가 `lookup` 부터 한다.
    until = lease.renew(Outbox.objects, row.pk, _mark(row), outbox.LEASE)
    if until is None:
        log.warning("Outbox %s: 차례가 왔을 때 임대가 끝나 있었다 — 건너뜀", row.pk)
        return
    row.locked_until = until
    handler = outbox.handler_for(row.topic)
    with _scope(row):
        if handler is None:
            if _finish(
                row,
                None,
                Outbox.Status.DEAD,
                f"처리기 없음: {row.topic}",
                lookup_first=attempt.unsure,
            ):
                tally.dead += 1
            return
        if attempt.unsure:
            try:
                shutdown.checkpoint()
                seen = handler.lookup(row)
            except Exception as error:  # 일시 조회 실패 — 다음 시도도 lookup 부터(E1 #80)
                log.warning(
                    "Outbox %s: 재조회 실패 — 다음 시도도 lookup 부터", row.pk, exc_info=error
                )
                retried = _retry(
                    row, handler, f"{type(error).__name__}: {error}", lookup_first=True
                )
                _count(tally, retried)
                return
            if seen is outbox.Seen.DONE:
                if _finish(row, handler, Outbox.Status.DONE, ""):
                    tally.done += 1
                return
            if seen is outbox.Seen.UNKNOWN:
                log.warning("Outbox %s: 앞 시도 결과를 알 수 없다 — unknown", row.pk)
                if _finish(row, handler, Outbox.Status.UNKNOWN, "재조회 불가: 사람 확인 필요"):
                    tally.unknown += 1
                    shutdown.notify(  # 상태 확정 뒤 — 느린 수신자가 종료를 붙들지 못한다
                        _what(row, "사람 확인 알림"),
                        lambda: worker_needs_human("재조회 불가", source=f"outbox:{row.topic}"),
                    )
                return
        shutdown.checkpoint()  # 미뤄 둔 끊김은 보내기 전에 올린다(보내지 않은 행으로 놓는다)
        attempt.unsure = True  # 여기서부터 끝 쓰기 전까지 터지면 보냈는지 모른다
        attempt.sent = True
        try:
            handler.send(row)
        except Exception as error:  # 갈래로 결과를 정한다(워커 결과 표)
            _settle(row, handler, error, tally)
            return
        if _finish(row, handler, Outbox.Status.DONE, ""):
            tally.done += 1


def _settle(row: Outbox, handler: outbox.Handler, error: Exception, tally: Tally) -> None:
    """`send` 단계 예외 → `worker_outcome`. 재시도·곧바로 dead·unknown(사람 확인). 결과 기록
    (`_retry`·`_finish`)은 끊지 않고, 그 뒤의 알림은 끊김 상한까지만 돈다(`shutdown.notify`)."""
    outcome = worker_outcome(error, phase="send")
    log.warning(
        "Outbox %s(%s): %s → %s", row.pk, row.topic, outcome.error, outcome.action, exc_info=error
    )
    if outcome.action == "retry":
        _count(tally, _retry(row, handler, outcome.error))
    elif outcome.action == "unknown":
        if _finish(row, handler, Outbox.Status.UNKNOWN, outcome.error):
            tally.unknown += 1
    elif _finish(row, handler, Outbox.Status.DEAD, outcome.error):
        tally.dead += 1
    shutdown.notify(  # 상태 확정 뒤
        _what(row, "운영 알림"),
        lambda: worker_report(error, outcome, source=f"outbox:{row.topic}"),
    )


def _what(row: Outbox, what: str) -> str:
    """로그에 남기는 「어느 행의 무슨 알림」 — 행 번호·topic 만(본문·비밀값 없음)."""
    return f"Outbox {row.pk}({row.topic}) {what}"


def _mark(row: Outbox) -> Q:
    """주인 표지 — 다른 워커가 다시 집었으면(`attempts` 증가) 맞는 행이 없다."""
    return Q(status=Outbox.Status.SENDING, attempts=row.attempts)


def _mine(row: Outbox) -> Q:
    """주인 조건 — 표지 AND 마감(`locked_until >= now`, 쓰는 순간의 now). 임대가 끝났으면 아무도
    다시 집지 않았어도 쓰지 않는다 — 만료 회수가 `lookup` 으로 결과를 정한다(E2 #81)."""
    return lease.held(_mark(row))


# 끝 상태 → 간선
_END_EDGES: dict[str, str] = {
    Outbox.Status.DONE: "finish",
    Outbox.Status.DEAD: "give_up",
    Outbox.Status.UNKNOWN: "uncertain",
}


def _count(tally: Tally, retried: bool | None) -> None:
    if retried is True:
        tally.retried += 1
    elif retried is False:
        tally.dead += 1


def _retry(
    row: Outbox, handler: outbox.Handler | None, error: str, *, lookup_first: bool = False
) -> bool | None:
    """다시 대기로(참) 또는 횟수를 다 써 dead(거짓). 임대를 잃었으면 아무것도 바꾸지 않는다(None) —
    새 주인의 상태를 덮지 않는다. `lookup_first` — 앞 시도의 결과를 아직 모른다(다음 집기가
    `lookup` 부터). `dead` 로 끝나도 같은 값을 쓴다 — 재큐가 표지를 지키므로 다시 돌린 행도
    `lookup` 부터 한다. 거짓이면 표지를 지운다(재조회가 `not_found` 로 끝난 뒤의 보내기 실패 등).
    상태 쓰기는 끊지 않고, 소진 알림(`worker_gave_up`)은 끊김 상한까지만 돈다."""
    failures = row.attempts
    if len(outbox.RETRY_MINUTES) < failures < row.max_attempts:
        # 간격표보다 몫이 큰 행(운영 재큐·`enqueue(max_attempts>8)`) — 표를 처음부터 다시 돈다.
        failures = (failures - 1) % len(outbox.RETRY_MINUTES) + 1
    delay = outbox.retry_delay(failures)
    if delay is None or row.attempts >= row.max_attempts:
        if not _finish(row, handler, Outbox.Status.DEAD, error, lookup_first=lookup_first):
            return None
        shutdown.notify(
            _what(row, "재시도 소진 알림"),
            lambda: worker_gave_up(error, source=f"outbox:{row.topic}"),
        )
        return False
    with shutdown.shield():
        written = OUTBOX.transition(
            Outbox.objects,
            row.pk,
            "retry",
            guard=_mine(row),
            due_at=now() + delay,
            locked_until=None,
            lookup_first=lookup_first,
            last_error=error[:2000],
        )
    return True if written else None


def _finish(
    row: Outbox,
    handler: outbox.Handler | None,
    status: str,
    error: str,
    *,
    lookup_first: bool = False,
) -> bool:
    """끝 상태를 쓴다 — 지금 임대 주인일 때만. 못 썼으면 거짓(처리기 `failed` 도 부르지 않는다).
    `lookup_first` — 결과를 모른 채 `dead` 로 끝나는 행만 참(재큐 뒤 `lookup` 부터). `done` 은
    닿았고, `unknown` 은 사람이 확인한 뒤 재큐하면 보낸다 — 둘 다 표지를 끈다."""
    with shutdown.committing(_what(row, f"끝 상태 {status}")):  # 상태 쓰기·커밋은 끊지 않는다
        written = OUTBOX.transition(
            Outbox.objects,
            row.pk,
            _END_EDGES[status],
            guard=_mine(row),
            locked_until=None,
            lookup_first=lookup_first,
            finished_at=now(),
            last_error=error[:2000] if error else row.last_error,
        )
        if written == 0:
            log.warning("Outbox %s: 임대를 잃어 끝 상태 %s 를 쓰지 않았다", row.pk, status)
            return False
        row.refresh_from_db()
        if handler is not None and status in (Outbox.Status.DEAD, Outbox.Status.UNKNOWN):
            # 같은 트랜잭션 안 — 끊김 상한에 끊겨도 끝 상태는 그대로 커밋된다
            shutdown.notify(_what(row, "failed 콜백"), lambda: _call_failed(row, handler))
    return True


def _call_failed(row: Outbox, handler: outbox.Handler) -> None:
    """처리기 `failed` 콜백. 콜백이 예외를 내도 행 상태는 그대로 두고 운영 로그에 남긴다 —
    콜백 실패가 재시도를 부르지 않는다(워커 결과 표)."""
    try:
        with transaction.atomic():
            handler.failed(row, row.last_error)
    except Exception:
        ops.exception(
            "Outbox %s(%s): failed 콜백 예외 — 행 상태 %s 는 그대로", row.pk, row.topic, row.status
        )
