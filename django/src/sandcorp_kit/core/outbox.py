"""Outbox — 커밋 뒤 외부 효과(spec/modules/core.md 「Outbox」·「외부 효과」).

- `enqueue` 는 업무 변경과 **같은 트랜잭션**에서 행을 쓴다. 롤백되면 행도 없다.
- 워커(`worker.run_once`)가 행을 집어 임대를 걸고 `sending` 으로 커밋한 뒤 처리기를 부른다.
- 처리기 오류는 갈래로 올린다(`Transient`·`Rejected`·`NeedsHuman` …). 워커가
  `core.errors.worker_outcome` 으로 행 결과를 정한다.
- 보낸 뒤 완료 기록 전에 죽으면 임대가 끝난 행을 다시 집고, 처리기 `lookup` 으로 이미
  보냈는지 먼저 본다. 알 수 없는 처리기면 `unknown`(사람 확인 대기).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import Enum
from typing import Protocol

from django.db import IntegrityError, transaction

from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import current_tenant_or_none
from sandcorp_kit.core.models import Outbox

# 재시도 간격(분). n 번째 실패 뒤 `RETRY_MINUTES[n-1]` 분 뒤에 다시. 8번째 실패에 dead.
RETRY_MINUTES = (1, 5, 15, 60, 180, 360, 720)
MAX_ATTEMPTS = len(RETRY_MINUTES) + 1
LEASE = timedelta(minutes=5)

Payload = Mapping[str, object]


class Seen(Enum):
    """`lookup` 결과 — 앞 시도가 외부에 닿았는가."""

    DONE = "done"  # 이미 처리됐다 → 완료로 기록
    NOT_FOUND = "not_found"  # 닿지 않았다 → 다시 보낸다
    UNKNOWN = "unknown"  # 알 수 없다 → `unknown`


class Handler(Protocol):
    """topic 하나의 처리기. 테넌트 행이면 그 테넌트 문맥 안에서 불린다."""

    def send(self, row: Outbox) -> None:
        """보낸다. 오류는 갈래로 올린다(워커 결과 표 — `core.errors.worker_outcome`): 일시 오류는
        `Transient`(재시도), 다시 해도 같은 결과는 `Rejected`·`NotFound`·`Conflict`·`NotPermitted`
        (곧바로 dead), 보냈는지 알 수 없으면 `NeedsHuman`(unknown — 다시 보내지 않는다)."""

    def lookup(self, row: Outbox) -> Seen:
        """임대가 끝난 `sending` 행을 다시 집었을 때, 보내기 전에 부른다."""

    def failed(self, row: Outbox, error: str) -> None:
        """행이 dead·unknown 으로 끝났다(업무 쪽 상태를 맞춘다)."""


_handlers: dict[str, Handler] = {}


def register(topic: str, handler: Handler) -> None:
    _handlers[topic] = handler


def handler_for(topic: str) -> Handler | None:
    return _handlers.get(topic)


@dataclass(frozen=True, slots=True)
class FunctionHandler:
    """함수 하나로 된 처리기. `lookup` 이 없으면 다시 집힌 행은 `unknown`."""

    func: Callable[[Outbox], None]
    seen: Callable[[Outbox], Seen] | None = None

    def send(self, row: Outbox) -> None:
        self.func(row)

    def lookup(self, row: Outbox) -> Seen:
        return Seen.UNKNOWN if self.seen is None else self.seen(row)

    def failed(self, row: Outbox, error: str) -> None:
        return None


def enqueue(
    topic: str,
    payload: Payload,
    *,
    idempotency_key: str,
    due_at: datetime | None = None,
    max_attempts: int = MAX_ATTEMPTS,
) -> Outbox:
    """행 하나를 쓴다. 바깥 트랜잭션 안에서 부른다(없으면 이 호출만 커밋된다).

    같은 (`topic`, `idempotency_key`) 가 이미 있으면 그 행을 돌려준다(중복 0).
    테넌트는 지금 문맥(없으면 null — 전역 작업).
    """
    if handler_for(topic) is None:
        raise LookupError(f"Outbox 처리기가 없는 topic: {topic}")
    tenant = current_tenant_or_none()
    at = now()
    row = Outbox(
        tenant=tenant,
        topic=topic,
        payload=dict(payload),
        idempotency_key=idempotency_key,
        due_at=due_at or at,
        max_attempts=max_attempts,
        created_at=at,
    )
    try:
        with transaction.atomic():
            row.save(force_insert=True)
    except IntegrityError:
        return Outbox.objects.get(topic=topic, idempotency_key=idempotency_key)
    return row


def retry_delay(failures: int) -> timedelta | None:
    """`failures` 번 실패한 뒤 다음 시도까지의 간격. 더 없으면 None(dead)."""
    if failures < 1 or failures > len(RETRY_MINUTES):
        return None
    return timedelta(minutes=RETRY_MINUTES[failures - 1])
