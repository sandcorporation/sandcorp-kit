"""Outbox — 커밋 뒤 외부 효과(spec/modules/core.md 「Outbox」·「외부 효과」).

- `enqueue` 는 업무 변경과 **같은 트랜잭션**에서 행을 쓴다. 롤백되면 행도 없다.
- 워커(`worker.run_once`)가 행을 집어 임대를 걸고 `sending` 으로 커밋한 뒤 처리기를 부른다.
- 처리기 오류는 갈래로 올린다(`Transient`·`Rejected`·`NeedsHuman` …). 워커가
  `core.errors.worker_outcome` 으로 행 결과를 정한다.
- 보낸 뒤 완료 기록 전에 죽으면 임대가 끝난 행을 다시 집고, 처리기 `lookup` 으로 이미
  보냈는지 먼저 본다. 알 수 없는 처리기면 `unknown`(사람 확인 대기).
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import Enum
from typing import Any, Final, Protocol, cast

from django.core.exceptions import ImproperlyConfigured
from django.db import IntegrityError, transaction
from django.db.models import Q

from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import current_tenant_or_none
from sandcorp_kit.core.errors import InvalidArgs, KitConfigError, NotFound
from sandcorp_kit.core.ext.registry import Registry, code_identity
from sandcorp_kit.core.models import Outbox, Tenant
from sandcorp_kit.core.scoped import update_rows
from sandcorp_kit.core.transitions import (
    DONE,
    FAILED,
    LEASED,
    NEEDS_HUMAN,
    NOW,
    OPEN,
    Edge,
    StateMachine,
)

# 재시도 간격(분). n 번째 실패 뒤 `RETRY_MINUTES[n-1]` 분 뒤에 다시. 8번째 실패에 dead.
RETRY_MINUTES = (1, 5, 15, 60, 180, 360, 720)
MAX_ATTEMPTS = len(RETRY_MINUTES) + 1
LEASE = timedelta(minutes=5)

Payload = Mapping[str, object]

ops = logging.getLogger("sandcorp_kit.ops")

_S = Outbox.Status
# 상태 전이표(M0.2 ②). 임대(열·주인 표지 `attempts`·길이·회수 식)는 `worker` 헬퍼가 소유한다.
OUTBOX = StateMachine(
    Outbox,
    kinds={
        _S.PENDING: OPEN,
        _S.SENDING: LEASED,
        _S.DONE: DONE,
        _S.DEAD: FAILED,
        _S.UNKNOWN: NEEDS_HUMAN,
    },
    initial={_S.PENDING},
    edges={
        # 워커 집기 — 지금 `claim` 식 그대로. guard 는 잠금 조회로 읽은 상태·attempts.
        "pick": Edge(
            {_S.PENDING, _S.SENDING},
            _S.SENDING,
            where=Q(status=_S.PENDING, due_at__lte=NOW)
            | Q(status=_S.SENDING, locked_until__lt=NOW),
        ),
        # 처리 결과 — guard 는 `_mine`(status=sending AND attempts=<집을 때>).
        "finish": Edge({_S.SENDING}, _S.DONE),
        "retry": Edge({_S.SENDING}, _S.PENDING),
        # 종료 신호로 놓아줌 — guard `_mark`(status=sending AND attempts=<집을 때>), 임대는 비운다.
        # 시작하지 않은 행은 `attempts-1`(그 시도를 셈에서 뺀다), 나갔을 수 있으면 `lookup_first`.
        "release": Edge({_S.SENDING}, _S.PENDING),
        "give_up": Edge({_S.SENDING}, _S.DEAD),
        "uncertain": Edge({_S.SENDING}, _S.UNKNOWN),
        # 집히기 전 취소(예약 호출·메시지) — 잠금 아래 pending 확인 뒤.
        "cancel": Edge({_S.PENDING}, _S.DONE),
        # 운영 재큐(`requeue`) — attempts 를 되돌리지 않는다(주인 표지 ABA 방지).
        "requeue": Edge({_S.DEAD, _S.UNKNOWN}, _S.PENDING, manual=True),
    },
)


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


def _validate_handler(topic: str, handler: Handler) -> None:
    """처리기 형식 — topic 은 빈 글이 아니고, 처리기는 `send`·`lookup`·`failed` 를 갖는다."""
    if not isinstance(topic, str) or not topic:
        raise ImproperlyConfigured(f"Outbox topic 이 틀렸다: {topic!r}")
    missing = [m for m in ("send", "lookup", "failed") if not callable(getattr(handler, m, None))]
    if missing:
        raise ImproperlyConfigured(f"Outbox 처리기 {topic}: {missing} 가 없다")


def _handler_identity(handler: Handler) -> object:
    """처리기 클래스, `FunctionHandler` 면 그 함수까지 — 함수만 다른 둘이 같은 처리기로 보여
    조용히 덮이지 않게."""
    if isinstance(handler, FunctionHandler):
        return (code_identity(type(handler)), code_identity(handler.func))
    return code_identity(type(handler))


# topic → 처리기. 같은 topic 에 다른 처리기 클래스(·함수)면 겹침(`RegistryConflict`).
HANDLERS: Registry[str, Handler] = Registry(
    "core.outbox.handlers",
    identity=_handler_identity,
    validate=_validate_handler,
)


def register(topic: str, handler: Handler) -> None:
    HANDLERS.register(topic, handler)


def handler_for(topic: str) -> Handler | None:
    return HANDLERS.get(topic)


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


_CONTEXT: Final = object()


def enqueue(
    topic: str,
    payload: Payload,
    *,
    idempotency_key: str,
    due_at: datetime | None = None,
    max_attempts: int = MAX_ATTEMPTS,
    tenant: Tenant | object | None = _CONTEXT,
) -> Outbox:
    """행 하나를 쓴다. 바깥 트랜잭션 안에서 부른다(없으면 이 호출만 커밋된다).

    `max_attempts` 는 총 시도 수다. 간격표(`RETRY_MINUTES`)보다 크면 표를 처음부터 다시 돈다 —
    재큐(`requeue`)가 늘린 몫과 같은 규칙이다.

    같은 (`topic`, `idempotency_key`) 가 이미 있으면 그 행을 돌려준다(중복 0).
    테넌트는 지금 문맥(없으면 null — 전역 작업). `tenant` 를 주면 그것(None 이면 전역 —
    `core.events.emit` 이 사건의 테넌트로 쓴다).
    """
    if handler_for(topic) is None:
        raise LookupError(f"Outbox 처리기가 없는 topic: {topic}")
    target = current_tenant_or_none() if tenant is _CONTEXT else cast("Tenant | None", tenant)
    at = now()
    row = Outbox(
        tenant=target,
        topic=topic,
        payload=dict(payload),
        idempotency_key=idempotency_key,
        due_at=due_at or at,
        max_attempts=max_attempts,
        created_at=at,
    )
    OUTBOX.check_initial(row.status)
    try:
        with transaction.atomic():
            row.save(force_insert=True)
    except IntegrityError:
        return Outbox.objects.get(topic=topic, idempotency_key=idempotency_key)
    return row


def hasten(
    *,
    topic: str,
    key_prefix: str | None = None,
    ids: Iterable[str] | None = None,
    tenant: Tenant | object | None = _CONTEXT,
) -> int:
    """조건에 맞는 대기(`pending`) 행의 다음 시도 시각을 지금으로 당긴다. 당긴 행 수를 돌려준다.

    한 번의 조건부 UPDATE — 읽고 나서 쓰지 않는다. 조건은 `status=pending AND locked_until IS NULL
    AND due_at > now AND tenant=<문맥> AND topic=… AND (key_prefix | ids)`.
    그래서 임대 중(`sending`)·`dead`·`unknown`·끝난 행·이미 지금 이전인 행(늦추지 않는다)·
    다른 테넌트 행은 그대로이고,
    `attempts`·`max_attempts`·`lookup_first`·`last_error` 는 건드리지 않는다(시각만).

    `key_prefix`(`idempotency_key` 의 접두)·`ids`(행 id) 중 하나는 있어야 한다 — 둘 다 없으면
    `topic` 만으로 전부를 당기게 되므로 `InvalidArgs`. 둘 다 주면 둘 다 맞아야 한다. `ids` 가
    비어 있으면 맞는 행이 없으니 0(질의 없음). 테넌트는 `enqueue` 와 같다(지금 문맥, 없으면 전역 행;
    `tenant` 를 주면 그것).
    """
    if not isinstance(topic, str) or not topic:
        raise InvalidArgs("topic 이 비었다", fields={"topic": ["required"]})
    if key_prefix is None and ids is None:
        raise InvalidArgs(
            "key_prefix 나 ids 가 있어야 한다 — topic 만으로 전부를 당기지 않는다",
            fields={"key_prefix": ["required"], "ids": ["required"]},
        )
    if key_prefix is not None and not key_prefix:
        raise InvalidArgs("key_prefix 가 비었다", fields={"key_prefix": ["blank"]})
    target = current_tenant_or_none() if tenant is _CONTEXT else cast("Tenant | None", tenant)
    at = now()
    condition = Q(
        topic=topic,
        status=_S.PENDING,
        locked_until__isnull=True,
        due_at__gt=at,
        tenant=target,
    )
    if key_prefix is not None:
        condition &= Q(idempotency_key__startswith=key_prefix)
    if ids is not None:
        wanted = list(ids)
        if not wanted:
            return 0
        condition &= Q(pk__in=wanted)
    return update_rows(Outbox.objects.filter(condition), due_at=at)


# topic → 재큐 적격 훅. 훅이 `Rejected` 를 올리면 재큐하지 않는다.
RequeueCheck = Callable[[Outbox], None]
_requeue_checks: dict[str, RequeueCheck] = {}


def requeue_check(topic: str) -> Callable[[RequeueCheck], RequeueCheck]:
    """topic 의 재큐 적격 훅을 등록한다. topic 마다 하나 — 겹치면 `KitConfigError`."""

    def register_check(fn: RequeueCheck) -> RequeueCheck:
        if _requeue_checks.get(topic, fn) is not fn:
            raise KitConfigError(f"재큐 훅이 겹친다: {topic}")
        _requeue_checks[topic] = fn
        return fn

    return register_check


def requeue(row_id: str, *, actor: str) -> Outbox:
    """dead·unknown 행을 다시 대기로(수동 간선 `requeue`) — 재큐의 한 길.

    `attempts` 는 그대로 두고 재시도 몫을 `attempts + MAX_ATTEMPTS` 로 늘린다. topic 훅이
    거부하면(`Rejected`) 행은 그대로다. 없는 행은 `NotFound`, 다른 상태는 `IllegalTransition`.
    """
    with transaction.atomic():
        row = Outbox.objects.select_for_update().filter(pk=row_id).first()
        if row is None:
            raise NotFound(f"Outbox {row_id} 이(가) 없다")
        OUTBOX.check(row.status, "requeue")
        check = _requeue_checks.get(row.topic)
        if check is not None:
            check(row)
        fields: dict[str, Any] = {
            "due_at": now(),
            "locked_until": None,
            "finished_at": None,
            "max_attempts": row.attempts + MAX_ATTEMPTS,
        }
        OUTBOX.transition_or_raise(Outbox.objects, row.pk, "requeue", **fields)
        OUTBOX.mirror(row, "requeue", **fields)
    ops.info("Outbox %s(%s) 재큐 — %s", row.pk, row.topic, actor)
    return row


def retry_delay(failures: int) -> timedelta | None:
    """`failures` 번 실패한 뒤 다음 시도까지의 간격. 더 없으면 None(dead)."""
    if failures < 1 or failures > len(RETRY_MINUTES):
        return None
    return timedelta(minutes=RETRY_MINUTES[failures - 1])
