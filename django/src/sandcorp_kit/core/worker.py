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
from django.db.models import Q

from sandcorp_kit.core import lease, outbox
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


def add_step(step: Callable[[str], int]) -> None:
    if step not in _extra_steps:
        _extra_steps.append(step)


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
    모른다: 다시 집힌 행이 아직 재조회로 결과를 정하지 못했거나, 이번에 `send` 를 불렀다."""

    unsure: bool


def beat(worker_id: str) -> None:
    WorkerHeartbeat.objects.update_or_create(worker_id=worker_id, defaults={"at": now()})


def claim(worker_id: str, limit: int = BATCH) -> list[tuple[Outbox, bool]]:
    """처리할 행을 집는다. (행, 다시 집힘 여부) — 다시 집힌 행은 앞 시도가 닿았을 수 있다."""
    at = now()
    ready = Q(status=Outbox.Status.PENDING, due_at__lte=at) | Q(
        status=Outbox.Status.SENDING, locked_until__lt=at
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
    """한 바퀴. 처리한 행 수를 센다."""
    worker_id = worker_id or default_worker_id()
    tally = Tally()
    batch = claim(worker_id)
    for index, (row, reclaimed) in enumerate(batch):
        tally.rows.append(row.pk)
        # 아직 차례가 오지 않은 행의 임대를 이어 준다 — 앞 행이 오래 걸려도 남에게 넘어가지 않게.
        lease.keep(Outbox.objects, ((r.pk, _mark(r), outbox.LEASE) for r, _ in batch[index + 1 :]))
        attempt = _Try(unsure=reclaimed)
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
    for step in list(_extra_steps):
        tally.steps += step(worker_id)
    return tally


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
                    worker_needs_human("재조회 불가", source=f"outbox:{row.topic}")  # 상태 확정 뒤
                return
        attempt.unsure = True  # 여기서부터 끝 쓰기 전까지 터지면 보냈는지 모른다
        try:
            handler.send(row)
        except Exception as error:  # 갈래로 결과를 정한다(워커 결과 표)
            _settle(row, handler, error, tally)
            return
        if _finish(row, handler, Outbox.Status.DONE, ""):
            tally.done += 1


def _settle(row: Outbox, handler: outbox.Handler, error: Exception, tally: Tally) -> None:
    """`send` 단계 예외 → `worker_outcome`. 재시도·곧바로 dead·unknown(사람 확인)."""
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
    worker_report(error, outcome, source=f"outbox:{row.topic}")  # 상태 확정 뒤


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
    `lookup` 부터 한다. 거짓이면 표지를 지운다(재조회가 `not_found` 로 끝난 뒤의 보내기 실패 등)."""
    failures = row.attempts
    if len(outbox.RETRY_MINUTES) < failures < row.max_attempts:
        # 간격표보다 몫이 큰 행(운영 재큐·`enqueue(max_attempts>8)`) — 표를 처음부터 다시 돈다.
        failures = (failures - 1) % len(outbox.RETRY_MINUTES) + 1
    delay = outbox.retry_delay(failures)
    if delay is None or row.attempts >= row.max_attempts:
        if not _finish(row, handler, Outbox.Status.DEAD, error, lookup_first=lookup_first):
            return None
        worker_gave_up(error, source=f"outbox:{row.topic}")
        return False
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
    with transaction.atomic():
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
            _call_failed(row, handler)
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
