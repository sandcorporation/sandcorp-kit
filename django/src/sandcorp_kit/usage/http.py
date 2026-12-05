"""사용량 HTTP — `path("kit/usage/", include(usage_urls(<요청 → 주체>)))`.

- `GET summary?filter[date__gte]=&group_by=date,call_type,model,subject` (`usage.read`):
  일 버킷 집계(목록 규약 `ListSpec`) — 합계·`unpriced_requests`·`incomplete`·표시 환산 `*_krw`.
- `GET limits` (`usage.read`): 효과 규칙·값·출처(`tenant`·`default`)와 테넌트 범위 카운터의
  `used`·`window_end`.
- `PUT limits/{rule_key} {limit, mode?, enabled?, reason, version?}` (`usage.manage`): 테넌트 값
  쓰기 — 사람만(`limits.set_limit`).

`*_krw` 는 설정 `USAGE["DISPLAY_KRW_PER_USD"]` 가 있을 때만 더한다(표시용 — 저장·한도·집계는 USD).
화면은 없다.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from decimal import ROUND_HALF_UP, Decimal
from typing import Final

from django.db.models import Count, Q, Sum
from django.http import HttpRequest, JsonResponse
from django.urls import URLPattern, path
from django.views.decorators.http import require_GET, require_http_methods

from sandcorp_kit.core.clock import now
from sandcorp_kit.core.errors import InvalidArgs, InvalidFilter
from sandcorp_kit.core.listing import INVALID_QUERY_MESSAGE, ListSpec
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.perm.check import require
from sandcorp_kit.usage import limits
from sandcorp_kit.usage.conf import display_krw_per_usd
from sandcorp_kit.usage.models import UsageBucket, UsageCounter, UsageLimit
from sandcorp_kit.usage.rules import TENANT, Applied, applied
from sandcorp_kit.usage.windows import window_of

PrincipalOf = Callable[[HttpRequest], Principal]
_WON: Final = Decimal(1)

# 집계 응답은 묶는 키(`group_by`)와 합이다 — 행 목록이 아니다.
SUMMARY = ListSpec(
    UsageBucket,
    fields=[
        "date",
        "subject",
        "call_type",
        "model",
        "requests",
        "input_tokens",
        "output_tokens",
        "cached_tokens",
        "cost_usd",
        "estimated_cost_usd",
        "unpriced_requests",
        "source",
        "complete",
    ],
    search=["call_type", "model"],
    filters={
        "date": ["exact", "gte", "lte"],
        "call_type": ["exact", "in"],
        "model": ["exact", "in"],
        "subject": ["exact", "in"],
        "source": ["exact"],
    },
    sorts=["date", "call_type", "model"],
    default_sort=["-date"],
    group_by=["date", "call_type", "model", "subject"],
)
_SUMS: Final = {
    "requests": Sum("requests"),
    "input_tokens": Sum("input_tokens"),
    "output_tokens": Sum("output_tokens"),
    "cached_tokens": Sum("cached_tokens"),
    "cost_usd": Sum("cost_usd"),
    "estimated_cost_usd": Sum("estimated_cost_usd"),
    "unpriced_requests": Sum("unpriced_requests"),
}
_ALIAS: Final = {name: f"sum_{name}" for name in _SUMS}
_LIMIT_BODY = {"limit", "mode", "enabled", "reason", "version"}


def _json(data: Mapping[str, object]) -> JsonResponse:
    return JsonResponse(data, json_dumps_params={"ensure_ascii": False})


def _krw(usd: Decimal, rate: Decimal) -> str:
    return str((usd * rate).quantize(_WON, rounding=ROUND_HALF_UP))


def _totals(row: Mapping[str, object], rate: Decimal | None) -> dict[str, object]:
    """집계 한 줄 — 합(없으면 0)·`incomplete`(가져온 불완전 행이 합에 들어 있음)·`*_krw`."""
    out: dict[str, object] = {
        name: row[alias] or (Decimal(0) if name.endswith("cost_usd") else 0)
        for name, alias in _ALIAS.items()
    }
    out["incomplete"] = bool(row["incomplete_rows"])
    if rate is not None:
        out["cost_krw"] = _krw(Decimal(str(out["cost_usd"])), rate)
    return out


def summary(principal: Principal, params: Mapping[str, str]) -> dict[str, object]:
    """`GET summary` 본문 — `group_by` 가 없으면 합계 하나, 있으면 묶음마다 합."""
    rest = dict(params)
    raw_groups = rest.pop("group_by", None)
    keys = [] if raw_groups is None else [g.strip() for g in raw_groups.split(",")]
    scopes = principal.scopes
    if raw_groups is not None and (
        not all(k in SUMMARY.group_by and SUMMARY.readable(k, scopes) for k in keys)
        or len(set(keys)) != len(keys)
        or "sort" in rest
    ):
        raise InvalidFilter(INVALID_QUERY_MESSAGE, fields={"group_by": ["invalid_filter"]})
    rows = SUMMARY.export_query(principal, rest).order_by()
    rate = display_krw_per_usd()
    aggregates = {
        **{_ALIAS[name]: expr for name, expr in _SUMS.items()},
        "incomplete_rows": Count("pk", filter=Q(complete=False)),
    }
    body: dict[str, object] = {"total": _totals(rows.aggregate(**aggregates), rate)}
    if keys:
        grouped = rows.values(*keys).annotate(**aggregates).order_by(*keys)
        body["groups"] = [
            {"key": {k: row[k] for k in keys}, **_totals(row, rate)} for row in grouped
        ]
    return body


def limit_json(entry: Applied) -> dict[str, object]:
    rule = entry.rule
    return {
        "rule": rule.key,
        "scope": rule.scope,
        "measure": rule.measure,
        "window": rule.window,
        "entry": rule.entry,
        "call_types": None if rule.call_types is None else list(rule.call_types),
        "models": None if rule.models is None else list(rule.models),
        "limit": rule.limit,
        "mode": rule.mode,
        "enabled": entry.enabled,
        "source": entry.source,
        "version": entry.version,
    }


def _counters(entries: list[Applied]) -> list[dict[str, object]]:
    """테넌트 범위 규칙의 지금 창 카운터 — `used`·`reserved`·`window_end`(센 것이 없으면 0)."""
    moment = now()
    found: list[dict[str, object]] = []
    for entry in entries:
        rule = entry.rule
        if rule.scope != TENANT:
            continue
        window = window_of(rule.window, moment)
        row = UsageCounter.objects.filter(
            rule_key=rule.key, scope_key="-", window_key=window.key
        ).first()
        found.append(
            {
                "rule": rule.key,
                "window": window.name,
                "window_key": window.key,
                "used": 0 if row is None else row.used,
                "reserved": 0 if row is None else row.reserved,
                "window_end": None if window.end is None else window.end.isoformat(),
            }
        )
    return found


def _body(request: HttpRequest) -> Mapping[str, object]:
    try:
        body = json.loads(request.body or b"{}")
    except ValueError as error:
        raise InvalidArgs("JSON 본문이 필요하다") from error
    if not isinstance(body, dict):
        raise InvalidArgs("JSON 객체가 필요하다")
    if unknown := body.keys() - _LIMIT_BODY:
        raise InvalidArgs("모르는 키가 있다", fields={k: ["not_allowed"] for k in unknown})
    return body


def _bad(key: str, value: object) -> InvalidArgs:
    return InvalidArgs(
        f"{key} 값이 틀렸다", fields={key: ["required" if value is None else "invalid"]}
    )


def _optional_int(body: Mapping[str, object], key: str) -> int | None:
    value = body.get(key)
    if value is None:
        return None
    if not isinstance(value, int) or isinstance(value, bool):
        raise _bad(key, value)
    return value


def _optional_text(body: Mapping[str, object], key: str) -> str | None:
    value = body.get(key)
    if value is not None and not isinstance(value, str):
        raise _bad(key, value)
    return value


def _required_limit(body: Mapping[str, object]) -> int:
    value = _optional_int(body, "limit")
    if value is None:
        raise _bad("limit", None)
    return value


def _flag(body: Mapping[str, object], key: str) -> bool:
    value = body.get(key, True)  # PUT 은 통째로 바꾼다 — 생략하면 켠다
    if not isinstance(value, bool):
        raise _bad(key, value)
    return value


def _row_json(row: UsageLimit) -> dict[str, object]:
    return {
        "rule": row.rule_key,
        "limit": row.limit,
        "mode": row.mode,
        "enabled": row.enabled,
        "version": row.version,
        "updated_at": row.updated_at.isoformat(),
    }


def usage_urls(principal_of: PrincipalOf) -> list[URLPattern]:
    @require_GET
    def summary_view(request: HttpRequest) -> JsonResponse:
        principal = principal_of(request)
        require(principal, limits.READ_SCOPE)
        return _json(summary(principal, request.GET.dict()))

    @require_GET
    def limits_view(request: HttpRequest) -> JsonResponse:
        require(principal_of(request), limits.READ_SCOPE)
        entries = applied()
        return _json({"data": [limit_json(e) for e in entries], "counters": _counters(entries)})

    @require_http_methods(["PUT"])
    def limit_view(request: HttpRequest, rule_key: str) -> JsonResponse:
        body = _body(request)
        row = limits.set_limit(
            principal_of(request),
            rule_key,
            limit=_required_limit(body),
            mode=_optional_text(body, "mode"),
            enabled=_flag(body, "enabled"),
            reason=_optional_text(body, "reason") or "",
            version=_optional_int(body, "version"),
        )
        return _json(_row_json(row))

    return [
        path("summary", summary_view),
        path("limits", limits_view),
        path("limits/<str:rule_key>", limit_view),
    ]
