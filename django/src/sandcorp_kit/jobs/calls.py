"""일회성 호출 — `schedule_at`(spec/modules/jobs.md 「일회성」).

Outbox 위에 얹는다: 호출자 트랜잭션 안에서 topic `jobs.call` 행을 쓰고, 시각이 되면 워커가
그 행의 테넌트 문맥에서 함수를 부른다. 부를 수 있는 함수는 `@task` 로 등록한 것뿐이다(DB 의
문자열로 아무 함수나 부르지 않는다). 함수는 다시 불려도 같은 결과여야 한다 — 임대가 끝난 행은
다시 부른다(`lookup` 은 `NOT_FOUND`).
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from datetime import datetime

from django.db import transaction

from sandcorp_kit.core import outbox
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import current_tenant_or_none
from sandcorp_kit.core.errors import Conflict
from sandcorp_kit.core.ids import new_ulid
from sandcorp_kit.core.models import Outbox

TOPIC = "jobs.call"
CANCELLED = "cancelled"

ops = logging.getLogger("sandcorp_kit.ops")

# 인자는 JSON 에서 키워드로 풀어 넘긴다 — 서명을 정적으로 따라갈 수 없다.
Task = Callable[..., object]

_tasks: dict[str, Task] = {}


def task_path(func: Task) -> str:
    return f"{func.__module__}.{func.__qualname__}"


def task[F: Task](func: F) -> F:
    """`schedule_at` 으로 부를 수 있게 등록한다."""
    _tasks[task_path(func)] = func
    return func


class CallNotQueued(Conflict):
    """워커가 이미 집었거나 끝난 호출은 취소·변경할 수 없다."""

    code = "call_not_queued"
    status = 409


def schedule_at(
    func: Task | str,
    at: datetime,
    args: Mapping[str, object] | None = None,
    *,
    key: str | None = None,
) -> Outbox:
    """`at` 에 `func(**args)` 를 부르도록 쌓는다. 같은 `key` 는 한 번만(앞 행을 돌려준다).

    `args` 는 JSON 으로 저장된다. 테넌트는 지금 문맥(없으면 전역).
    """
    path = func if isinstance(func, str) else task_path(func)
    if path not in _tasks:
        raise LookupError(f"@task 로 등록하지 않은 함수: {path}")
    return outbox.enqueue(
        TOPIC,
        {"func": path, "args": dict(args or {})},
        idempotency_key=key or f"call:{path}:{new_ulid()}",
        due_at=at,
    )


def pending(key_prefix: str) -> list[Outbox]:
    """지금 테넌트의 아직 집히지 않은 호출 중 key 가 `key_prefix` 로 시작하는 것."""
    return list(
        Outbox.objects.filter(
            topic=TOPIC,
            tenant=current_tenant_or_none(),
            status=Outbox.Status.PENDING,
            idempotency_key__startswith=key_prefix,
        ).order_by("due_at", "id")
    )


def _locked(row: Outbox) -> Outbox:
    locked = Outbox.objects.select_for_update().filter(pk=row.pk, topic=TOPIC).first()
    if locked is None or locked.status != Outbox.Status.PENDING:
        raise CallNotQueued("이미 집혔거나 끝난 호출이다")
    return locked


def cancel(row: Outbox) -> Outbox:
    """아직 집히지 않은 호출을 취소한다(`done`·`last_error="cancelled"`). 아니면 409."""
    with transaction.atomic():
        locked = _locked(row)
        locked.status = Outbox.Status.DONE
        locked.finished_at = now()
        locked.last_error = CANCELLED
        locked.save(update_fields=["status", "finished_at", "last_error"])
    return locked


def reschedule(row: Outbox, at: datetime) -> Outbox:
    with transaction.atomic():
        locked = _locked(row)
        locked.due_at = at
        locked.save(update_fields=["due_at"])
    return locked


class CallHandler:
    """topic `jobs.call` 처리기. 함수 오류는 재시도(Outbox 간격), 등록 없는 함수는 dead."""

    def send(self, row: Outbox) -> None:
        func = _tasks.get(str(row.payload.get("func", "")))
        if func is None:
            raise outbox.GiveUp(f"등록되지 않은 함수: {row.payload.get('func')}")
        args = row.payload.get("args") or {}
        if not isinstance(args, dict):
            raise outbox.GiveUp("args 는 객체여야 한다")
        try:
            func(**args)
        except Exception as error:  # 함수 오류는 무엇이든 재시도 대상(dead 까지)
            raise outbox.Retry(f"{type(error).__name__}: {error}") from error

    def lookup(self, row: Outbox) -> outbox.Seen:
        return outbox.Seen.NOT_FOUND

    def failed(self, row: Outbox, error: str) -> None:
        ops.error("예약 호출 %s(%s) 실패: %s", row.pk, row.payload.get("func"), error)
