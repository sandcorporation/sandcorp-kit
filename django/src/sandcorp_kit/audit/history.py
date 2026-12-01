"""객체 이력 타임라인 — `history(obj)` 와 `GET /kit/audit/<type>/<id>/`."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import TypedDict

from django.db import models
from django.http import HttpRequest, JsonResponse
from django.urls import URLPattern, path
from django.views.decorators.http import require_GET

from sandcorp_kit.audit.chain import format_at
from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.audit.tracking import Tracked, label_of, tracked_by_label
from sandcorp_kit.core.context import current_tenant
from sandcorp_kit.core.errors import NotFound
from sandcorp_kit.core.fields import field_rule
from sandcorp_kit.core.principal import Principal


class TimelineActor(TypedDict):
    sub: str
    kind: str
    display: str


class TimelineItem(TypedDict):
    at: str
    actor: TimelineActor
    via: str
    action: str
    changes: dict[str, object]
    ai_draft: object


def timeline(tracked: Tracked, target_id: object, scopes: Iterable[str]) -> list[TimelineItem]:
    """문맥 테넌트의 업무 변경 기록, 오래된 것부터. 읽을 수 없는 필드(`read_scope`)는 뺀다."""
    held = frozenset(scopes)
    hidden = {
        f.name
        for f in tracked.fields
        if (scope := field_rule(tracked.model, f.name).read_scope) and scope not in held
    }
    events = AuditEvent.objects.filter(
        tenant_id=current_tenant().pk,
        kind=AuditEvent.Kind.CHANGE,
        target_type=tracked.label,
        target_id=str(target_id),
    ).order_by("at", "id")
    return [
        {
            "at": format_at(e.at),
            "actor": {"sub": e.actor_sub, "kind": e.actor_kind, "display": e.actor_display},
            "via": e.via,
            "action": e.action,
            "changes": {k: v for k, v in e.changes.items() if k not in hidden},
            "ai_draft": e.meta.get("ai_draft"),
        }
        for e in events
    ]


def history(obj: models.Model, scopes: Iterable[str] = ()) -> list[TimelineItem]:
    tracked = tracked_by_label(label_of(type(obj)))
    if tracked is None or tracked.model is not type(obj):
        raise ValueError(f"{type(obj).__name__} 는 track() 하지 않았다")
    return timeline(tracked, obj.pk, scopes)


PrincipalOf = Callable[[HttpRequest], Principal]


def audit_urls(principal_of: PrincipalOf) -> list[URLPattern]:
    """`path("kit/audit/", include(audit_urls(<요청 → 주체>)))`. 주체의 스코프로 필드를 거른다."""

    @require_GET
    def object_timeline(request: HttpRequest, target_type: str, target_id: str) -> JsonResponse:
        principal = principal_of(request)
        tracked = tracked_by_label(target_type)
        if tracked is None:
            raise NotFound("감사 대상 종류가 없다")
        items = timeline(tracked, target_id, principal.scopes)
        return JsonResponse({"items": items}, json_dumps_params={"ensure_ascii": False})

    return [path("<str:target_type>/<str:target_id>/", object_timeline, name="kit-audit-timeline")]
