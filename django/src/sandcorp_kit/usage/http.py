"""사용량 HTTP(spec/openapi/usage.yaml, `ninja` extra).

`api.add_router("kit/usage/", router(<요청 → 주체>))`.

- `GET summary?filter[date__gte]=&group_by=date,call_type,model,subject` (`usage.read`):
  일 버킷 집계(목록 규약 `ListSpec`) — 합계·`unpriced_requests`·`incomplete`·표시 환산 `*_krw`.
- `GET limits` (`usage.read`): 효과 규칙·값·출처(`tenant`·`default`)와 테넌트 범위 카운터의
  `used`·`window_end`.
- `PUT limits/{rule_key} {limit, mode?, enabled?, reason, version?}` (`usage.manage`): 테넌트 값
  쓰기 — 사람만(`limits.set_limit`).

`*_krw` 는 설정 `USAGE["DISPLAY_KRW_PER_USD"]` 가 있을 때만 더한다(표시용 — 저장·한도·집계는 USD).
- `GET metrics` (`usage.metrics`): 버킷 합계(`call_type`·`model` 별)를 내보내기 어댑터의
  노출 형식으로
  렌더한다(Slot `usage.exporter` 의 `prometheus` — pull). 프로세스 안 카운터를 읽지 않는다. 바인딩이
  없으면 404.

화면은 없다.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from decimal import Decimal
from typing import Annotated, Any, Final

from django.db.models import Count, Q, Sum
from django.http import HttpRequest, HttpResponse
from ninja import Router
from pydantic import ConfigDict, Field, WithJsonSchema, field_validator

from sandcorp_kit.core.api import (
    TENANT_HEADER,
    JsonBody,
    KitIn,
    KitOut,
    PrincipalOf,
    errors,
    field_error,
    headers,
    kit_router,
    object_body,
    seal,
)
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import current_tenant
from sandcorp_kit.core.errors import InvalidFilter, NotFound
from sandcorp_kit.core.listing import INVALID_QUERY_MESSAGE, ListSpec
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.perm.check import require
from sandcorp_kit.usage import exporting, limits
from sandcorp_kit.usage.conf import display_krw_per_usd
from sandcorp_kit.usage.models import UsageBucket, UsageCounter, UsageLimit
from sandcorp_kit.usage.rules import HARD, SOFT, TENANT, Applied, applied
from sandcorp_kit.usage.values import krw
from sandcorp_kit.usage.windows import window_of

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


_DateTime = Annotated[str, Field(json_schema_extra={"format": "date-time"})]
_MODES = [HARD, SOFT]
_Mode = Annotated[str, WithJsonSchema({"type": "string", "enum": _MODES})]
_Window = Annotated[
    str, WithJsonSchema({"type": "string", "enum": ["minute", "day", "month", "total"]})
]
_Source = Annotated[str, WithJsonSchema({"type": "string", "enum": ["tenant", "default"]})]


class KitUsageLimitPutIn(KitIn):
    # `reason` 은 서비스가 빈 글을 거부한다 — 필수는 문서에 따로 적는다.
    model_config = ConfigDict(extra="forbid", json_schema_extra={"required": ["limit", "reason"]})

    limit: int = Field(json_schema_extra={"minimum": 0})
    mode: Annotated[
        str | None, WithJsonSchema({"type": ["string", "null"], "enum": [*_MODES, None]})
    ] = None
    enabled: bool = True  # PUT 은 통째로 바꾼다 — 생략하면 켠다
    reason: Annotated[
        str | None, WithJsonSchema({"type": "string", "minLength": 1, "maxLength": 200})
    ] = None
    version: int | None = None

    @field_validator("limit", "enabled", mode="before")
    @classmethod
    def _not_null(cls, value: object) -> object:
        if value is None:
            raise field_error("required")
        return value


class KitUsageTotals(KitOut):
    requests: int
    input_tokens: int
    output_tokens: int
    cached_tokens: int
    cost_usd: str
    estimated_cost_usd: str
    unpriced_requests: int
    incomplete: bool
    # 표시 환율이 있을 때만 붙는다 — 없으면 키째 빠지고 null 은 나가지 않는다.
    cost_krw: Annotated[str | None, WithJsonSchema({"type": "string"})] = None


class KitUsageGroup(KitUsageTotals):
    key: dict[str, str | None]


class KitUsageSummary(KitOut):
    total: KitUsageTotals
    groups: list[KitUsageGroup] = Field(default_factory=list)  # `group_by` 없으면 키째 빠진다


class KitUsageRule(KitOut):
    rule: str
    scope: str
    measure: str
    window: _Window
    entry: str | None
    call_types: list[str] | None
    models: list[str] | None
    limit: int
    mode: _Mode
    enabled: bool
    source: _Source
    version: int


class KitUsageCounter(KitOut):
    rule: str
    window: str
    window_key: str
    used: int
    reserved: int
    window_end: Annotated[
        str | None, WithJsonSchema({"type": ["string", "null"], "format": "date-time"})
    ]


class KitUsageLimits(KitOut):
    data: list[KitUsageRule]
    counters: list[KitUsageCounter]


class KitUsageLimitValue(KitOut):
    rule: str
    limit: int
    mode: _Mode
    enabled: bool
    version: int
    updated_at: _DateTime


def _totals(row: Mapping[str, object], rate: Decimal | None) -> dict[str, object]:
    """집계 한 줄 — 합(없으면 0)·`incomplete`(가져온 불완전 행이 합에 들어 있음)·`*_krw`."""
    out: dict[str, object] = {
        name: row[alias] or (Decimal(0) if name.endswith("cost_usd") else 0)
        for name, alias in _ALIAS.items()
    }
    out["incomplete"] = bool(row["incomplete_rows"])
    if rate is not None:
        out["cost_krw"] = krw(Decimal(str(out["cost_usd"])), rate)
    for name in ("cost_usd", "estimated_cost_usd"):
        out[name] = str(out[name])
    return out


def _key_text(value: object) -> object:
    return value.isoformat() if isinstance(value, date) else value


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
            {"key": {k: _key_text(row[k]) for k in keys}, **_totals(row, rate)} for row in grouped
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


def _row_json(row: UsageLimit) -> dict[str, object]:
    return {
        "rule": row.rule_key,
        "limit": row.limit,
        "mode": row.mode,
        "enabled": row.enabled,
        "version": row.version,
        "updated_at": row.updated_at.isoformat(),
    }


def metric_rows() -> list[exporting.MetricRow]:
    """지금 테넌트의 버킷 합계 — `(call_type, model)` 별. 주체·날짜는 묶어서 지운다."""
    grouped = (
        UsageBucket.objects.order_by()
        .values("call_type", "model")
        .annotate(**{_ALIAS[name]: expr for name, expr in _SUMS.items()})
        .order_by("call_type", "model")
    )
    rows: list[Mapping[str, Any]] = list(grouped)
    return [
        exporting.MetricRow(
            call_type=row["call_type"],
            model=row["model"],
            requests=row["sum_requests"] or 0,
            input_tokens=row["sum_input_tokens"] or 0,
            output_tokens=row["sum_output_tokens"] or 0,
            cached_tokens=row["sum_cached_tokens"] or 0,
            cost_usd=row["sum_cost_usd"] or Decimal(0),
            unpriced_requests=row["sum_unpriced_requests"] or 0,
        )
        for row in rows
    ]


def metrics_text() -> tuple[str, str]:
    """`(본문, 내용 형식)` — pull 능력이 있는 바인딩이 없으면 `NotFound`."""
    from sandcorp_kit.usage.prometheus import CONTENT_TYPE
    from sandcorp_kit.usage.slots import exporter

    keys = exporting.bound_keys(exporting.PULL)
    if not keys:
        raise NotFound("지표 내보내기가 꺼져 있다")
    return exporter.resolve(keys[0]).render(metric_rows(), current_tenant().slug), CONTENT_TYPE


def router(principal_of: PrincipalOf) -> Router:
    routes = kit_router("kit-usage")
    tenant = headers(TENANT_HEADER)

    def who(request: HttpRequest) -> Principal:
        return request.auth  # type: ignore[attr-defined, no-any-return]  # `auth` 결과

    def reader(request: HttpRequest) -> Principal:
        principal = principal_of(request)
        require(principal, limits.READ_SCOPE)
        return principal

    def scraper(request: HttpRequest) -> Principal:
        principal = principal_of(request)
        require(principal, limits.METRICS_SCOPE)
        return principal

    @routes.get(
        "summary",
        auth=reader,
        throttle=[],
        response={200: KitUsageSummary, **errors(400, 401, 403)},
        operation_id="getUsageSummary",
        url_name="kit-usage-summary",
        summary="일 버킷 집계(합계 또는 묶음별 합)",
        openapi_extra=tenant,
    )
    def summary_view(request: HttpRequest) -> dict[str, object]:
        # 질의는 목록 규약(`SUMMARY`)의 동적 문법이라 서비스 파서가 읽는다.
        return summary(who(request), request.GET.dict())

    @routes.get(
        "limits",
        auth=reader,
        throttle=[],
        response={200: KitUsageLimits, **errors(401, 403)},
        operation_id="listUsageLimits",
        url_name="kit-usage-limits",
        summary="효과 규칙·값·출처와 테넌트 범위 카운터",
        openapi_extra=tenant,
    )
    def limits_view(request: HttpRequest) -> dict[str, object]:
        entries = applied()
        return {"data": [limit_json(e) for e in entries], "counters": _counters(entries)}

    @routes.get(
        "metrics",
        auth=scraper,
        throttle=[],
        response={200: None, **errors(401, 403, 404)},
        operation_id="getUsageMetrics",
        url_name="kit-usage-metrics",
        summary="버킷 합계를 노출 형식(Prometheus 텍스트)으로",
        openapi_extra={
            **tenant,
            "responses": {200: {"content": {"text/plain": {"schema": {"type": "string"}}}}},
        },
    )
    def metrics_view(request: HttpRequest) -> HttpResponse:
        body, content_type = metrics_text()
        return HttpResponse(body, content_type=content_type)

    @routes.put(
        "limits/{rule_key}",
        auth=principal_of,
        throttle=[],
        response={200: KitUsageLimitValue, **errors(400, 401, 403, 409)},
        operation_id="putUsageLimit",
        url_name="kit-usage-limit",
        summary="테넌트의 규칙 값을 바꾼다(감사 한 행)",
        openapi_extra=tenant,
    )
    def limit_view(
        request: HttpRequest, rule_key: str, payload: JsonBody[KitUsageLimitPutIn] = object_body()
    ) -> dict[str, object]:
        row = limits.set_limit(
            who(request),
            rule_key,
            limit=payload.limit,
            mode=payload.mode,
            enabled=payload.enabled,
            reason=payload.reason or "",
            version=payload.version,
        )
        return _row_json(row)

    return seal(routes)
