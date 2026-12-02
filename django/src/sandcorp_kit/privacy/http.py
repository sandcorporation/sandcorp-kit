"""접속기록 HTTP — `path("kit/privacy/", include(privacy_urls(<요청 → 주체>)))`.

| 길 | 뜻 |
|---|---|
| `GET access-log` | 접속기록 목록(`action`·`since`·`until`·`page`) — 최신순 |
| `GET access-review` | 점검 보고서(대량 다운로드·업무 시간 밖·사슬 검증) |

둘 다 `privacy.read` 스코프. 기록을 고치거나 지우는 길은 없다.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable

from django.http import HttpRequest, JsonResponse
from django.urls import URLPattern, path
from django.views.decorators.http import require_GET

from sandcorp_kit.core.errors import InvalidFilter
from sandcorp_kit.core.listing import INVALID_QUERY_MESSAGE, query_params
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.perm.check import require
from sandcorp_kit.privacy import review
from sandcorp_kit.privacy.models import AccessLog
from sandcorp_kit.privacy.reveal import SCOPE_ACCESS_READ

PrincipalOf = Callable[[HttpRequest], Principal]
PAGE_SIZE = 50
MAX_PAGE = 100_000


def _day(params: dict[str, str], key: str) -> dt.datetime | None:
    if key not in params:
        return None
    try:
        return review.parse_day(params.pop(key))
    except Exception as error:  # KitConfigError — 입력 날짜가 틀렸다
        raise InvalidFilter(INVALID_QUERY_MESSAGE, fields={key: ["invalid_filter"]}) from error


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


def privacy_urls(principal_of: PrincipalOf) -> list[URLPattern]:
    @require_GET
    def access_log(request: HttpRequest) -> JsonResponse:
        require(principal_of(request), SCOPE_ACCESS_READ)
        params = query_params(request)
        since, until = _day(params, "since"), _day(params, "until")
        action = params.pop("action", "")
        page_text = params.pop("page", "1")
        bad = {k: ["invalid_filter"] for k in params}
        if action and action not in AccessLog.Action.values:
            bad["action"] = ["invalid_filter"]
        if bad:
            raise InvalidFilter(INVALID_QUERY_MESSAGE, fields=bad)
        if not page_text.isdecimal() or not 0 < int(page_text) <= MAX_PAGE:
            raise InvalidFilter(INVALID_QUERY_MESSAGE, fields={"page": ["invalid_filter"]})
        page = int(page_text)
        rows = AccessLog.objects.order_by("-chain_seq")
        if action:
            rows = rows.filter(action=action)
        if since:
            rows = rows.filter(at__gte=since)
        if until:
            rows = rows.filter(at__lt=until)
        start = (page - 1) * PAGE_SIZE
        items = [_item(r) for r in rows[start : start + PAGE_SIZE]]
        return JsonResponse(
            {"items": items, "total": rows.count(), "page": page, "page_size": PAGE_SIZE},
            json_dumps_params={"ensure_ascii": False},
        )

    @require_GET
    def access_review(request: HttpRequest) -> JsonResponse:
        require(principal_of(request), SCOPE_ACCESS_READ)
        params = query_params(request)
        since, until = _day(params, "since"), _day(params, "until")
        if params:
            raise InvalidFilter(
                INVALID_QUERY_MESSAGE, fields={k: ["invalid_filter"] for k in params}
            )
        report = review.review(since, until)
        return JsonResponse(report.as_json(), json_dumps_params={"ensure_ascii": False})

    return [
        path("access-log", access_log, name="kit-privacy-access-log"),
        path("access-review", access_review, name="kit-privacy-access-review"),
    ]
