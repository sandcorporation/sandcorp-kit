"""`GET /kit/audit/{type}/{id}/` — 객체 이력 타임라인(spec/openapi/audit.yaml, `ninja` extra)."""

from __future__ import annotations

from typing import Annotated, Any

from django.http import HttpRequest
from ninja import Router
from pydantic import Field, WithJsonSchema

from sandcorp_kit.audit.history import AUDIT_READ, TimelineItem, timeline
from sandcorp_kit.audit.security import deny
from sandcorp_kit.audit.tracking import tracked_by_label
from sandcorp_kit.core.api import (
    REQUEST_ID_HEADER,
    TENANT_HEADER,
    KitOut,
    PrincipalOf,
    errors,
    headers,
    kit_router,
    seal,
)
from sandcorp_kit.core.errors import NotFound
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.core.scopes import has_scope

# 서비스가 남긴 값 그대로 낸다(`record` 의 값은 `[이전, 이후]` 가 아닐 수 있다) — 타입은 문서용.
_Changes = Annotated[
    dict[str, Any],
    WithJsonSchema(
        {"type": "object", "additionalProperties": {"type": "array", "minItems": 2, "maxItems": 2}}
    ),
]


class KitAuditActor(KitOut):
    sub: str
    kind: str
    display: str


class KitAuditTimelineItem(KitOut):
    at: str = Field(json_schema_extra={"format": "date-time"})
    actor: KitAuditActor
    via: str
    action: str
    action_label: str
    changes: _Changes
    labels: dict[str, str]
    shown: dict[str, list[str | None]]
    ai_draft: Any


class KitAuditTimeline(KitOut):
    items: list[KitAuditTimelineItem]


def router(principal_of: PrincipalOf) -> Router:
    """`api.add_router("kit/audit/", router(<요청 → 주체>))`.

    `audit.read` 가 있어야 읽고, 주체의 스코프로 필드를 거른다.
    """
    routes = kit_router("kit-audit")

    def reader(request: HttpRequest) -> Principal:
        principal = principal_of(request)
        if not has_scope(principal.scopes, AUDIT_READ):
            raise deny(AUDIT_READ)
        return principal

    @routes.get(
        "{target_type}/{target_id}/",
        auth=reader,
        throttle=[],
        response={200: KitAuditTimeline, **errors(401, 403, 404)},
        operation_id="objectTimeline",
        url_name="kit-audit-timeline",
        summary="객체 이력 타임라인(오래된 것부터)",
        openapi_extra=headers(TENANT_HEADER, REQUEST_ID_HEADER),
    )
    def object_timeline(
        request: HttpRequest, target_type: str, target_id: str
    ) -> dict[str, list[TimelineItem]]:
        principal: Principal = request.auth  # type: ignore[attr-defined]  # ninja 가 `auth` 결과를 싣는다
        tracked = tracked_by_label(target_type)
        if tracked is None:
            raise NotFound("감사 대상 종류가 없다")
        return {"items": timeline(tracked, target_id, principal.scopes)}

    return seal(routes)
