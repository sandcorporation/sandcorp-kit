"""`kit_worker` 본체(spec/modules/core.md 「워커」).

한 바퀴(`run_once`): 처리할 행을 `SELECT … FOR UPDATE SKIP LOCKED` 로 집어 임대를 걸고
`sending` 으로 커밋한다 → 행마다 처리기를 부른다 → 결과를 기록한다. Redis·Celery 없이 DB 만.
"""

from __future__ import annotations

import logging
import os
import socket
from collections.abc import Callable
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass, field
from datetime import timedelta

from django.db import transaction
from django.db.models import Q

from sandcorp_kit.core import outbox
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Outbox, WorkerHeartbeat

log = logging.getLogger("sandcorp_kit.worker")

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
            reclaimed = row.status == Outbox.Status.SENDING
            row.status = Outbox.Status.SENDING
            row.locked_until = at + outbox.LEASE
            row.attempts += 1
            row.save(update_fields=["status", "locked_until", "attempts"])
            claimed.append((row, reclaimed))
    return claimed


def run_once(worker_id: str | None = None) -> Tally:
    """한 바퀴. 처리한 행 수를 센다."""
    worker_id = worker_id or default_worker_id()
    tally = Tally()
    for row, reclaimed in claim(worker_id):
        tally.rows.append(row.pk)
        _process(row, reclaimed, tally)
    for step in list(_extra_steps):
        tally.steps += step(worker_id)
    return tally


def _scope(row: Outbox) -> AbstractContextManager[object]:
    return nullcontext() if row.tenant is None else with_tenant(row.tenant)


def _process(row: Outbox, reclaimed: bool, tally: Tally) -> None:
    handler = outbox.handler_for(row.topic)
    with _scope(row):
        if handler is None:
            _finish(row, None, Outbox.Status.DEAD, f"처리기 없음: {row.topic}")
            tally.dead += 1
            return
        if reclaimed:
            seen = handler.lookup(row)
            if seen is outbox.Seen.DONE:
                _finish(row, handler, Outbox.Status.DONE, "")
                tally.done += 1
                return
            if seen is outbox.Seen.UNKNOWN:
                log.warning("Outbox %s: 앞 시도 결과를 알 수 없다 — unknown", row.pk)
                _finish(row, handler, Outbox.Status.UNKNOWN, "재조회 불가: 사람 확인 필요")
                tally.unknown += 1
                return
        try:
            handler.send(row)
        except outbox.Uncertain as error:
            _finish(row, handler, Outbox.Status.UNKNOWN, str(error) or type(error).__name__)
            tally.unknown += 1
            return
        except outbox.GiveUp as error:
            _finish(row, handler, Outbox.Status.DEAD, str(error) or type(error).__name__)
            tally.dead += 1
            return
        except outbox.Retry as error:
            if _retry(row, handler, str(error) or type(error).__name__):
                tally.retried += 1
            else:
                tally.dead += 1
            return
        _finish(row, handler, Outbox.Status.DONE, "")
        tally.done += 1


def _retry(row: Outbox, handler: outbox.Handler, error: str) -> bool:
    delay = outbox.retry_delay(row.attempts)
    if delay is None or row.attempts >= row.max_attempts:
        _finish(row, handler, Outbox.Status.DEAD, error)
        return False
    row.status = Outbox.Status.PENDING
    row.due_at = now() + delay
    row.locked_until = None
    row.last_error = error[:2000]
    row.save(update_fields=["status", "due_at", "locked_until", "last_error"])
    return True


def _finish(row: Outbox, handler: outbox.Handler | None, status: str, error: str) -> None:
    with transaction.atomic():
        row.status = status
        row.locked_until = None
        row.finished_at = now()
        if error:
            row.last_error = error[:2000]
        row.save(update_fields=["status", "locked_until", "finished_at", "last_error"])
        if handler is not None and status in (Outbox.Status.DEAD, Outbox.Status.UNKNOWN):
            handler.failed(row, row.last_error)
