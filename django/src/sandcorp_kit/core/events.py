"""이벤트 구독 멱등 — `emit`·`@subscriber`·`core.event` 배달(spec/modules/core.md 「구독」, M0.2 ⑤).

    @subscriber("sheets.import.committed", group="demo.welcome_students")
    def welcome(event: EventEnvelope) -> None: ...

    emit("sheets.import.committed", aggregate=job, payload={"job": job.pk})

Outbox **위에 얹는다** — `emit` 은 업무 트랜잭션 안에서 구독 그룹마다 Outbox 행 하나(topic
`core.event`)를 쓰고, 워커의 `core.event` 처리기가 `ProcessedEvent` 로 한 번만 구독자를 부른다.
구독자는 앱의 `subscribers.py` 에 둔다(앱 적재 때 모은다 — `SUBSCRIBERS`).
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final, Literal, TypedDict, cast
from urllib.parse import quote

from django.db import IntegrityError, models, transaction
from django.dispatch import Signal

from sandcorp_kit.core import outbox
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.conf import kit_settings
from sandcorp_kit.core.context import current_tenant_or_none
from sandcorp_kit.core.effects import (  # 표지·가드는 effects 에 — 여기서도 쓸 수 있게 다시 낸다
    SubscriberSideEffect as SubscriberSideEffect,
)
from sandcorp_kit.core.effects import current_delivery, delivering
from sandcorp_kit.core.effects import guard_effect as guard_effect
from sandcorp_kit.core.errors import KitConfigError, Rejected
from sandcorp_kit.core.ext.registry import Registry, code_identity, testing
from sandcorp_kit.core.ids import new_ulid
from sandcorp_kit.core.integrity import is_violation
from sandcorp_kit.core.models import Outbox, ProcessedEvent, Tenant
from sandcorp_kit.core.principal import Principal

log = logging.getLogger("sandcorp_kit.ops")

TOPIC: Final = "core.event"
KIT_SOURCE: Final = "kit"
UNIQUE_KEY: Final = "kit_core_processedevent_key"
KEY_VERSION: Final = "v1"
DEFAULT_REPLAY_DAYS: Final = 400
_GROUP = re.compile(r"[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)+")

DeadlineBasis = Literal["occurred_at", "received_at"]
JSON = None | bool | int | float | str | list["JSON"] | dict[str, "JSON"]


# --- 오류 ---
class EventTooOld(Rejected):
    """수신 기한(`EVENTS.REPLAY_DAYS`) 밖 사건 — `emit`·배달·재큐가 거부한다."""

    code = "event_too_old"
    status = 400


# --- 저장: event_key ---
def _field(value: str) -> str:
    return quote(value, safe="", encoding="utf-8") if ("%" in value or "|" in value) else value


def event_key(tenant_id: str | None, source: str, name: str, group: str, event_id: str) -> str:
    """멱등 키 `(tenant, source, name, group, event_id)` 의 정규 직렬화 SHA-256(16진 64자).

    `"v1|tenant|source|name|group|event_id"` — 각 칸의 `%`·`|` 는 퍼센트 인코딩, 전역 사건의
    tenant 는 `-`. NULL 을 키에 두지 않는다.
    """
    parts = [KEY_VERSION, "-" if tenant_id is None else _field(tenant_id)]
    parts += [_field(source), _field(name), _field(group), _field(event_id)]
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()


# --- 선언 ---
# 키트 이벤트 이름(spec/events.md 와 같아야 한다 — 시험이 대조한다). 앱은 `declare_event` 로 더한다.
KIT_EVENTS: Final = (
    "perm.role.changed",
    "notify.message.sent",
    "notify.message.failed",
    "notify.message.delivered",
    "jobs.run.failed",
    "ai.run.completed",
    "ai.proposal.created",
    "ai.proposal.decided",
    "ai.proposal.executed",
    "ai.rule.toggled",
    "sheets.import.committed",
)
EVENTS: set[str] = set(KIT_EVENTS)


def declare_event(name: str) -> str:
    """앱 이벤트 이름을 더한다(`<모듈>.<대상>.<과거형>`). 겹치면 설정 오류."""
    if not _GROUP.fullmatch(name) or name.count(".") < 2:
        raise KitConfigError(f"이벤트 이름은 `<모듈>.<대상>.<과거형>`: {name!r}")
    if name in EVENTS:
        raise KitConfigError(f"이벤트 이름이 겹친다: {name!r}")
    EVENTS.add(name)
    return name


def _known(name: str) -> None:
    if name not in EVENTS:
        raise KitConfigError(f"spec/events.md 에 없는 이벤트: {name!r}")


class ActorJson(TypedDict):
    sub: str
    kind: str
    via: str


class EnvelopeJson(TypedDict):
    event_id: str
    source: str
    name: str
    tenant_id: str | None
    aggregate: str | None
    occurred_at: str
    received_at: str
    deadline_basis: DeadlineBasis
    schema_version: int
    payload: dict[str, JSON]
    actor: ActorJson | None


@dataclass(frozen=True)
class EventEnvelope:
    """구독자가 받는 봉투. `payload` 는 id 만(개인정보 원문 없음)."""

    event_id: str
    source: str
    name: str
    tenant_id: str | None
    aggregate: str | None
    occurred_at: datetime
    received_at: datetime
    deadline_basis: DeadlineBasis
    schema_version: int
    payload: Mapping[str, JSON]
    actor: ActorJson | None

    @property
    def deadline_at(self) -> datetime:
        """수신 기한의 기준 시각."""
        return self.occurred_at if self.deadline_basis == "occurred_at" else self.received_at

    def key(self, group: str) -> str:
        return event_key(self.tenant_id, self.source, self.name, group, self.event_id)

    def to_json(self) -> EnvelopeJson:
        return EnvelopeJson(
            event_id=self.event_id,
            source=self.source,
            name=self.name,
            tenant_id=self.tenant_id,
            aggregate=self.aggregate,
            occurred_at=self.occurred_at.isoformat(),
            received_at=self.received_at.isoformat(),
            deadline_basis=self.deadline_basis,
            schema_version=self.schema_version,
            payload=dict(self.payload),
            actor=self.actor,
        )

    @classmethod
    def from_json(cls, data: EnvelopeJson) -> EventEnvelope:
        return cls(
            event_id=data["event_id"],
            source=data["source"],
            name=data["name"],
            tenant_id=data["tenant_id"],
            aggregate=data["aggregate"],
            occurred_at=datetime.fromisoformat(data["occurred_at"]),
            received_at=datetime.fromisoformat(data["received_at"]),
            deadline_basis=data["deadline_basis"],
            schema_version=data["schema_version"],
            payload=data["payload"],
            actor=data["actor"],
        )


Handler = Callable[[EventEnvelope], None]


@dataclass(frozen=True)
class Subscriber:
    name: str
    group: str
    func: Handler


def _declared_in_place(module: str) -> bool:
    """`subscribers.py` 위치 — `TESTING` 일 때만 시험 모듈(`tests` 꾸러미·`test_*`)도 된다."""
    parts = module.split(".")
    if parts[-1] == "subscribers":
        return True
    return testing() and ("tests" in parts or parts[-1].startswith("test_"))


def _validate(key: tuple[str, str], found: Subscriber) -> None:
    """`events.md` 이름·그룹 형식·`subscribers.py` 위치 — 선언·`replace`·`override` 가 지난다."""
    if key != (found.name, found.group):
        raise KitConfigError(f"구독 키 {key} 가 {found.name} / {found.group} 와 다르다")
    _known(found.name)
    if not _GROUP.fullmatch(found.group):
        raise KitConfigError(f"구독 그룹은 `<모듈>.<…>` 소문자: {found.group!r}")
    module = getattr(found.func, "__module__", "") or ""
    if not _declared_in_place(module):
        raise KitConfigError(f"구독자는 앱의 subscribers.py 에 둔다: {found.name} / {module}")


# (이벤트 이름, 그룹) → 구독자. 같은 키·같은 함수(모듈 재적재)면 갱신, 다르면 겹침.
SUBSCRIBERS: Registry[tuple[str, str], Subscriber] = Registry(
    "core.events.subscribers",
    identity=lambda found: (found.name, found.group, code_identity(found.func)),
    validate=_validate,
)


def subscriber(name: str, *, group: str) -> Callable[[Handler], Handler]:
    """구독자 선언(앱의 `subscribers.py`). 없는 이벤트·틀린 그룹·`(event, group)` 겹침은
    설정 오류."""
    _known(name)
    if not _GROUP.fullmatch(group):
        raise KitConfigError(f"구독 그룹은 `<모듈>.<…>` 소문자: {group!r}")

    def register(func: Handler) -> Handler:
        SUBSCRIBERS.register((name, group), Subscriber(name, group, func))
        return func

    return register


def subscribers_for(name: str) -> list[Subscriber]:
    """그 이벤트의 구독자(그룹순)."""
    return [SUBSCRIBERS[(name, group)] for group in groups_for(name)]


def groups_for(name: str) -> list[str]:
    return sorted(group for event, group in SUBSCRIBERS if event == name)


# --- 수신 기한 ---
def replay_days() -> int:
    events = kit_settings().get("EVENTS", {})
    value = cast(Mapping[str, object], events).get("REPLAY_DAYS", DEFAULT_REPLAY_DAYS)
    return int(str(value))


def check_deadline(envelope: EventEnvelope) -> None:
    """기준 시각이 `now − REPLAY_DAYS` 보다 오래됐으면 `EventTooOld`(경계 정각은 받는다)."""
    limit = now() - timedelta(days=replay_days())
    if envelope.deadline_at < limit:
        raise EventTooOld(
            f"수신 기한 밖 사건: {envelope.name} {envelope.event_id}"
            f"({envelope.deadline_basis}={envelope.deadline_at.isoformat()})"
        )


# --- 발행 ---
def _aggregate(value: models.Model | None) -> str | None:
    if value is None:
        return None
    return f"{value._meta.app_label}.{value._meta.object_name}:{value.pk}"


_CONTEXT: Final = object()


def emit(
    name: str,
    *,
    payload: Mapping[str, JSON],
    aggregate: models.Model | None = None,
    tenant: Tenant | object | None = _CONTEXT,
    actor: Principal | None = None,
    source: str = KIT_SOURCE,
    event_id: str | None = None,
    occurred_at: datetime | None = None,
    stable_occurred_at: bool = False,
    signal: Signal | None = None,
    sender: object = None,
    signal_kwargs: Mapping[str, object] | None = None,
) -> EventEnvelope:
    """사건 하나를 낸다 — 업무 트랜잭션 안에서 부른다(롤백되면 행도 없다).

    `signal` 을 주면 그 동기 신호를 먼저 그대로 보낸다(같은 트랜잭션, 모델 인스턴스를 넘김).
    그다음 구독 그룹마다 Outbox 행 하나(topic `core.event`, `idempotency_key` = `event_key`).
    구독자가 없으면 행 0. 테넌트는 `tenant`(None 이면 전역) → 없으면 지금 문맥.

    바깥 사건(웹훅)은 `source="<어댑터>:<계정 ID>"`·`event_id=<바깥 id>`·`occurred_at=<바깥 시각>`.
    수신 기한 기준은 키트 사건과 `stable_occurred_at=True` 출처면 `occurred_at`, 아니면 이
    호출의 `received_at` 이다.
    """
    _known(name)
    json.dumps(payload)  # JSON 이 아니면 TypeError — 행에 쓸 수 없다
    external = source != KIT_SOURCE
    if external and not event_id:
        raise KitConfigError("바깥 사건은 event_id(바깥 id)가 필요하다")
    received = now()
    target = current_tenant_or_none() if tenant is _CONTEXT else cast(Tenant | None, tenant)
    envelope = EventEnvelope(
        event_id=event_id or new_ulid(),
        source=source,
        name=name,
        tenant_id=None if target is None else str(target.pk),
        aggregate=_aggregate(aggregate),
        occurred_at=(occurred_at or received) if external else received,
        received_at=received,
        deadline_basis="occurred_at" if (not external or stable_occurred_at) else "received_at",
        schema_version=1,
        payload=dict(payload),
        actor=None if actor is None else ActorJson(sub=actor.sub, kind=actor.kind, via=actor.via),
    )
    check_deadline(envelope)
    if signal is not None:
        signal.send(sender=sender, **dict(signal_kwargs or {}))
    for group in groups_for(name):
        outbox.enqueue(
            TOPIC,
            {"envelope": cast(JSON, envelope.to_json()), "group": group},
            idempotency_key=envelope.key(group),
            tenant=target,
        )
    return envelope


# --- 배달 ---
def follow_up(topic: str, payload: Mapping[str, JSON], *, name: str) -> Outbox:
    """구독자가 내는 Outbox 행 — `idempotency_key` 는 `<group>:<event_key>:<name>` 로 고정."""
    delivery = current_delivery()
    if delivery is None:
        raise KitConfigError("follow_up 은 구독자 배달 안에서만 부른다")
    key = f"{delivery.group}:{delivery.key}:{name}"
    return outbox.enqueue(topic, payload, idempotency_key=key)


def _unpack(row: Outbox) -> tuple[EventEnvelope, str]:
    data = cast(Mapping[str, object], row.payload)
    envelope = EventEnvelope.from_json(cast(EnvelopeJson, data["envelope"]))
    return envelope, str(data["group"])


class EventHandler:
    """Outbox topic `core.event` 처리기 — 워커가 `with_tenant`·`ops_scope` 안에서 부른다."""

    def send(self, row: Outbox) -> None:
        envelope, group = _unpack(row)
        found = SUBSCRIBERS.get((envelope.name, group))
        if found is None:
            raise Rejected(f"구독이 없다: {envelope.name} / {group}")
        try:
            check_deadline(envelope)
        except EventTooOld:
            log.warning("구독 배달 %s: 수신 기한 밖 — dead", row.pk)
            raise
        key = envelope.key(group)
        with transaction.atomic():
            try:
                with transaction.atomic():
                    ProcessedEvent.objects.create(
                        event_key=key,
                        tenant_id=envelope.tenant_id,
                        source=envelope.source,
                        name=envelope.name,
                        group=group,
                        event_id=envelope.event_id,
                        processed_at=now(),
                    )
            except IntegrityError as error:
                if not is_violation(error, ProcessedEvent, UNIQUE_KEY):
                    raise
                log.info("구독 배달 %s: 이미 처리됨(%s)", row.pk, key)
                return
            with delivering(group, key):
                found.func(envelope)

    def lookup(self, row: Outbox) -> outbox.Seen:
        """임대가 끝난 행 — 처리 표에 같은 `event_key` 가 있으면 끝(구독자를 다시 안 부름)."""
        envelope, group = _unpack(row)
        done = ProcessedEvent.objects.filter(event_key=envelope.key(group)).exists()
        return outbox.Seen.DONE if done else outbox.Seen.NOT_FOUND

    def failed(self, row: Outbox, error: str) -> None:
        log.error("구독 배달 %s(%s) 실패: %s", row.pk, row.idempotency_key, error)


outbox.register(TOPIC, EventHandler())


@outbox.requeue_check(TOPIC)
def _requeue_within_deadline(row: Outbox) -> None:
    """`core.event` 재큐 적격 — 수신 기한 밖 사건은 재큐하지 않는다(두 CLI 같은 길)."""
    envelope, _ = _unpack(row)
    check_deadline(envelope)
