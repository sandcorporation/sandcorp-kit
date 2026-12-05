"""객체 이력 타임라인 — `history(obj)` 와 `timeline`. HTTP 는 `audit.http`."""

from __future__ import annotations

from collections.abc import Iterable
from typing import TypedDict

from django.db import models

from sandcorp_kit.audit.chain import format_at
from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.audit.tracking import Tracked, label_of, tracked_by_label
from sandcorp_kit.core.context import current_tenant
from sandcorp_kit.core.fields import can_read, field_rule, pii_kind, pii_policy
from sandcorp_kit.core.scopes import has_scope


class TimelineActor(TypedDict):
    sub: str
    kind: str
    display: str


class TimelineItem(TypedDict):
    at: str
    actor: TimelineActor
    via: str
    action: str
    action_label: str
    changes: dict[str, object]
    labels: dict[str, str]
    shown: dict[str, list[str | None]]
    ai_draft: object


# `<label>.created` 같은 기본 동작의 이름. 서비스가 정한 동작은 이름 그대로.
VERBS = {"created": "등록", "updated": "수정", "deleted": "삭제"}


def _action_label(tracked: Tracked, action: str) -> str:
    noun, _, verb = action.rpartition(".")
    if noun == tracked.label and verb in VERBS:
        return f"{tracked.model._meta.verbose_name} {VERBS[verb]}"
    return action


def _actor_display(kind: str, display: str) -> str:
    """AI 실행 주체(`ai:proposal:<id>`)는 「AI」로 — 제안 번호는 `sub` 에 남는다."""
    return "AI" if kind == "ai" else display


# FK 대상 모델이 표시 필드를 선언하는 클래스 속성(`kit_display = "name"`). 없으면 pk 만 보인다.
KIT_DISPLAY_ATTR = "kit_display"


def _related_display(target: type[models.Model], pk: object, held: frozenset[str]) -> str:
    """FK 대상의 표시값. 대상이 선언한 표시 필드를 보는 주체가 읽을 수 있을 때만 그 값, 아니면 pk.

    `__str__` 은 쓰지 않는다 — 대상의 `read_scope`·`secret` 필드를 돌려줄 수 있다.
    표시 필드가 개인정보(`pii`)면 개인정보 정책의 마스킹을 거친 값이다.
    """
    name = getattr(target, KIT_DISPLAY_ATTR, None)
    if not isinstance(name, str) or not can_read(target, name, held):
        return str(pk)
    found = target._default_manager.filter(pk=pk).values_list(name, flat=True).first()
    if found in (None, ""):
        return str(pk)
    # 개인정보 표시 필드는 목록·상세와 같은 마스킹 함수로 — 이력에만 원문이 나오지 않게.
    kind, policy = pii_kind(target, name), pii_policy()
    return str(policy.mask(kind, found)) if kind is not None and policy is not None else str(found)


class _Shower:
    """기록된 값 → 사람이 읽는 값. 선택지는 라벨, FK 는 대상의 표시 필드(없거나 못 읽으면 pk)."""

    def __init__(self, tracked: Tracked, held: frozenset[str] = frozenset()) -> None:
        self.by_name = {f.name: f for f in tracked.fields}
        self.held = held
        self.related: dict[tuple[str, object], str] = {}

    def __call__(self, name: str, value: object) -> str | None:
        if value is None or value == "":
            return None
        field = self.by_name.get(name)
        if field is None:
            return str(value)
        if field.choices:
            return str(dict(field.flatchoices).get(value, value))
        target = field.related_model
        if field.is_relation and isinstance(target, type):
            key = (name, value)
            if key not in self.related:
                self.related[key] = _related_display(target, value, self.held)
            return self.related[key]
        if isinstance(value, bool):
            return "예" if value else "아니오"
        return str(value)


def timeline(tracked: Tracked, target_id: object, scopes: Iterable[str]) -> list[TimelineItem]:
    """문맥 테넌트의 업무 변경 기록, 오래된 것부터. 읽을 수 없는 필드(`read_scope`)는 뺀다."""
    held = frozenset(scopes)
    hidden = {
        f.name
        for f in tracked.fields
        if (scope := field_rule(tracked.model, f.name).read_scope) and not has_scope(held, scope)
    }
    events = AuditEvent.objects.filter(
        tenant_id=current_tenant().pk,
        kind=AuditEvent.Kind.CHANGE,
        target_type=tracked.label,
        target_id=str(target_id),
    ).order_by("at", "id")
    names = {f.name: str(f.verbose_name) for f in tracked.fields}
    show = _Shower(tracked, held)
    items: list[TimelineItem] = []
    for e in events:
        changes = {k: v for k, v in e.changes.items() if k not in hidden}
        pairs = {k: v for k, v in changes.items() if isinstance(v, list) and len(v) == 2}
        items.append(
            {
                "at": format_at(e.at),
                "actor": {
                    "sub": e.actor_sub,
                    "kind": e.actor_kind,
                    "display": _actor_display(e.actor_kind, e.actor_display),
                },
                "via": e.via,
                "action": e.action,
                "action_label": _action_label(tracked, e.action),
                "changes": changes,
                "labels": {k: names.get(k, k) for k in changes},
                "shown": {k: [show(k, b), show(k, a)] for k, (b, a) in pairs.items()},
                "ai_draft": e.meta.get("ai_draft"),
            }
        )
    return items


# 타임라인을 HTTP 로 읽는 스코프. 없으면 403 `insufficient_scope` 와 보안 기록.
AUDIT_READ = "audit.read"


def history(obj: models.Model, scopes: Iterable[str] = ()) -> list[TimelineItem]:
    tracked = tracked_by_label(label_of(type(obj)))
    if tracked is None or tracked.model is not type(obj):
        raise ValueError(f"{type(obj).__name__} 는 track() 하지 않았다")
    return timeline(tracked, obj.pk, scopes)
