"""접속기록 HTTP(spec/openapi/privacy.yaml, `ninja` extra).

`api.add_router("kit/privacy/", router(<요청 → 주체>))`.

| 길 | 뜻 |
|---|---|
| `GET access-log` | 접속기록 목록(`action`·`since`·`until`·`page`) — 최신순 |
| `GET access-review` | 점검 보고서(대량 다운로드·업무 시간 밖·사슬 검증) |

둘 다 `privacy.read` 스코프(질의 검증보다 먼저). 기록을 고치거나 지우는 길은 없다.
"""

from __future__ import annotations

import datetime as dt
from typing import Annotated, Any

from django.http import HttpRequest
from ninja import Query, Router
from pydantic import Field, WithJsonSchema, field_validator

from sandcorp_kit.core.api import (
    TENANT_HEADER,
    KitOut,
    KnownQuery,
    PrincipalOf,
    errors,
    field_error,
    headers,
    kit_router,
    seal,
)
from sandcorp_kit.core.errors import KitConfigError
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.perm.check import require
from sandcorp_kit.privacy import review
from sandcorp_kit.privacy.models import AccessLog
from sandcorp_kit.privacy.reveal import SCOPE_ACCESS_READ

PAGE_SIZE = 50
MAX_PAGE = 100_000

# 질의 값은 글로 받아 서비스 파서의 문법 그대로 본다(느슨한 정수 변환을 쓰지 않는다).
_ActionText = Annotated[
    str, WithJsonSchema({"type": "string", "enum": list(AccessLog.Action.values)})
]
_PageText = Annotated[str, WithJsonSchema({"type": "integer", "minimum": 1, "maximum": MAX_PAGE})]
_DateTime = Annotated[str, Field(json_schema_extra={"format": "date-time"})]
_Detail = Annotated[Any, WithJsonSchema({"type": "object", "additionalProperties": True})]


class KitPrivacyPeriodQuery(KnownQuery):
    since: str | None = Field(None, description="`YYYY-MM-DD`(포함)")
    until: str | None = Field(None, description="`YYYY-MM-DD`(미포함)")

    @field_validator("since", "until")
    @classmethod
    def _day(cls, value: str | None) -> str | None:
        if value is not None:
            try:
                review.parse_day(value)
            except KitConfigError as error:  # 입력 날짜가 틀렸다
                raise field_error("invalid_filter") from error
        return value

    def period(self) -> tuple[dt.datetime | None, dt.datetime | None]:
        since = None if self.since is None else review.parse_day(self.since)
        until = None if self.until is None else review.parse_day(self.until)
        return since, until


class KitPrivacyAccessLogQuery(KitPrivacyPeriodQuery):
    action: _ActionText = ""
    page: _PageText = "1"

    @field_validator("action")
    @classmethod
    def _known_action(cls, value: str) -> str:
        if value and value not in AccessLog.Action.values:
            raise field_error("invalid_filter")
        return value

    @field_validator("page")
    @classmethod
    def _positive_page(cls, value: str) -> str:
        if not value.isdecimal() or not 0 < int(value) <= MAX_PAGE:
            raise field_error("invalid_filter")
        return value


class KitPrivacyAccessLogItem(KitOut):
    id: str
    at: _DateTime
    user_id: str
    actor_display: str
    ip: str
    action: str
    target_type: str
    target_id: str
    count: int
    reason: str
    detail: _Detail


class KitPrivacyAccessLogPage(KitOut):
    items: list[KitPrivacyAccessLogItem]
    total: int
    page: int
    page_size: int


class KitPrivacyFlagged(KitOut):
    id: str
    at: _DateTime
    user_id: str
    actor_display: str
    action: str
    target_type: str
    count: int
    reason: str
    flags: list[str]


class KitPrivacyReview(KitOut):
    since: _DateTime
    until: _DateTime
    total: int
    by_action: dict[str, int]
    flagged: list[KitPrivacyFlagged]
    chain_ok: bool
    chain_break: str


def _item(row: AccessLog) -> dict[str, object]:
    return {
        "id": row.pk,
        "at": row.at.isoformat(),
        "user_id": row.user_id,
        "actor_display": row.actor_display,
        "ip": row.ip,
        "action": row.action,
        "target_type": row.target_type,
        "target_id": row.target_id,
        "count": row.count,
        "reason": row.reason,
        "detail": row.detail,
    }


def router(principal_of: PrincipalOf) -> Router:
    routes = kit_router("kit-privacy")

    def reader(request: HttpRequest) -> Principal:
        principal = principal_of(request)
        require(principal, SCOPE_ACCESS_READ)
        return principal

    @routes.get(
        "access-log",
        auth=reader,
        throttle=[],
        response={200: KitPrivacyAccessLogPage, **errors(400, 401, 403)},
        operation_id="listAccessLog",
        url_name="kit-privacy-access-log",
        summary="접속기록 목록(최신순, 50건씩)",
        openapi_extra=headers(TENANT_HEADER),
    )
    def access_log(
        request: HttpRequest, query: Query[KitPrivacyAccessLogQuery]
    ) -> dict[str, object]:
        since, until = query.period()
        page = int(query.page)
        rows = AccessLog.objects.order_by("-chain_seq")
        if query.action:
            rows = rows.filter(action=query.action)
        if since:
            rows = rows.filter(at__gte=since)
        if until:
            rows = rows.filter(at__lt=until)
        start = (page - 1) * PAGE_SIZE
        items = [_item(r) for r in rows[start : start + PAGE_SIZE]]
        return {"items": items, "total": rows.count(), "page": page, "page_size": PAGE_SIZE}

    @routes.get(
        "access-review",
        auth=reader,
        throttle=[],
        response={200: KitPrivacyReview, **errors(400, 401, 403)},
        operation_id="accessReview",
        url_name="kit-privacy-access-review",
        summary="접속기록 점검 보고서(기본 지난 30일) — 대량·업무 시간 밖 표시와 사슬 검증",
        openapi_extra=headers(TENANT_HEADER),
    )
    def access_review(
        request: HttpRequest, query: Query[KitPrivacyPeriodQuery]
    ) -> dict[str, object]:
        return review.review(*query.period()).as_json()

    return seal(routes)
