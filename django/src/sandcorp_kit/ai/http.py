"""AI HTTP(spec/openapi/ai.yaml, `ninja` extra).

`api.add_router("kit/ai/", router(<요청 → 주체>))`.

| 길 | 스코프 | 뜻 |
|---|---|---|
| `GET runs?purpose=&status=` | `ai.read` | 최근 실행 50건(새것부터) |
| `GET budget` | `ai.read` | 이번 달 한도·사용·예약 |
| `GET proposals?filter[status]=pending` | `ai.approve` | 제안 50건(새것부터) |
| `POST proposals/{id}/approve {draft_text?, version?, note?}` | `ai.approve`·동작 | 승인·실행 |
| `POST proposals/{id}/reject {note, version?}` | `ai.approve` | 반려 |
| `GET rules` | `ai.read` | 규칙과 집계(`runs_7d`·`auto_7d`·`pending`·`failed_7d`) |
| `PATCH rules/{id} {enabled?, mode?, version?}` | `ai.manage` | 켜기/끄기·mode(auto 는 세션) |
| `GET rules/{id}/runs` | `ai.read` | 걸림 50건(새것부터) |
| `GET connections` | `ai.read` | MCP 연결·알림·AI 어댑터와 권한 범위 |

결정(approve·reject)은 키트 웹 세션 + 최근 인증(10분)만 — Bearer 토큰은 403 `session_required`.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Annotated, Any

from django.http import HttpRequest
from ninja import Query, Router, Schema
from pydantic import ConfigDict, Field, WithJsonSchema, field_validator

from sandcorp_kit.ai import budget, queue, rules
from sandcorp_kit.ai.connections import connections as list_connections
from sandcorp_kit.ai.labels import label
from sandcorp_kit.ai.models import AiRun, Proposal, Rule, RuleRun
from sandcorp_kit.ai.serialize import action_label, proposal_json
from sandcorp_kit.ai.usage import MONTHLY_COST_RULE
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
from sandcorp_kit.core.errors import InvalidArgs
from sandcorp_kit.core.principal import SESSION_ISSUER, Principal
from sandcorp_kit.perm.check import require
from sandcorp_kit.usage.conf import display_krw_per_usd
from sandcorp_kit.usage.context import NONE_KEY
from sandcorp_kit.usage.values import krw
from sandcorp_kit.usage.windows import window_of

MICRO = Decimal(1_000_000)
_STEP = Decimal("0.000001")
READ_SCOPE = "ai.read"


def _enum(values: list[str]) -> WithJsonSchema:
    return WithJsonSchema({"type": "string", "enum": values})


_DateTime = Annotated[str, Field(json_schema_extra={"format": "date-time"})]
_OptionalDateTime = Annotated[
    str | None, WithJsonSchema({"type": ["string", "null"], "format": "date-time"})
]
# 표시 환율이 있을 때만 붙는 칸 — 없으면 키째 빠지고 null 은 나가지 않는다.
_Krw = Annotated[str | None, WithJsonSchema({"type": "string"})]
_RunStatus = Annotated[str, _enum(list(AiRun.Status.values))]
_ProposalStatus = Annotated[str, _enum(list(Proposal.Status.values))]
_Mode = Annotated[str, _enum(list(Rule.Mode.values))]
_Object = Annotated[Any, WithJsonSchema({"type": "object", "additionalProperties": True})]
_Condition = Annotated[
    Any,
    WithJsonSchema(
        {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"field": {"type": "string"}, "op": {"type": "string"}, "value": {}},
            },
        }
    ),
]
# 최근 인증보다 뒤에 보는 칸이라 날 값을 받는다 — 타입은 문서용.
_Version = Annotated[Any, WithJsonSchema({"type": ["integer", "null"]})]


class KitAiRunsQuery(Schema):
    purpose: str = ""
    status: _RunStatus = ""


class KitAiProposalsQuery(Schema):
    status: _ProposalStatus = Field("", alias="filter[status]")

    @field_validator("status")
    @classmethod
    def _known_status(cls, value: str) -> str:
        if value and value not in Proposal.Status.values:
            raise field_error("invalid", "모르는 상태")
        return value


class KitAiProposalApproveIn(KitIn):
    model_config = ConfigDict(extra="forbid")

    draft_text: str | None = None
    version: int | None = None
    note: str | None = None


class KitAiProposalRejectIn(KitIn):
    model_config = ConfigDict(extra="forbid")

    note: str
    version: int | None = None

    @field_validator("note", mode="before")
    @classmethod
    def _given(cls, value: object) -> object:
        if value is None:
            raise field_error("required", "note 는 문자열이다")
        return value


class KitAiRulePatchIn(KitIn):
    model_config = ConfigDict(extra="forbid")

    enabled: bool | None = None
    mode: Annotated[
        str | None,
        WithJsonSchema({"type": ["string", "null"], "enum": [*Rule.Mode.values, None]}),
    ] = None
    version: _Version = None


class KitAiPromptRef(KitOut):
    key: str
    version: int


class KitAiRun(KitOut):
    id: str
    purpose: str
    prompt_version: KitAiPromptRef | None
    provider: str
    model: str
    input_ref: str
    input_digest: str
    output: Any
    usage: _Object
    cost_usd: str
    cost_krw: _Krw = None
    latency_ms: int
    status: _RunStatus
    error: str
    principal_kind: str
    fallback_from: str | None
    created_at: _DateTime


class KitAiRuns(KitOut):
    data: list[KitAiRun]


class KitAiBudget(KitOut):
    month: str
    limit_usd: str | None
    spent_usd: str
    reserved_usd: str
    limit_krw: _Krw = None
    spent_krw: _Krw = None
    reserved_krw: _Krw = None


class KitAiTarget(KitOut):
    type: str
    id: str


class KitAiProposal(KitOut):
    id: str
    action: str
    action_label: str
    target: KitAiTarget | None
    preview: Any
    draft_text: str
    reason: str
    ai_run: str | None
    ai_draft: bool
    origin: Annotated[str, _enum(list(Proposal.Origin.values))]
    rule: int | None
    requested_by_user: str
    requested_via: str
    status: _ProposalStatus
    version: int
    decision_kind: Annotated[
        str | None,
        WithJsonSchema({"type": ["string", "null"], "enum": [*Proposal.DecisionKind.values, None]}),
    ]
    decided_by_user: str | None
    decided_at: _OptionalDateTime
    decision_note: str
    edited: bool
    failure: str | None
    result: Any
    expires_at: _DateTime
    created_at: _DateTime


class KitAiProposals(KitOut):
    data: list[KitAiProposal]


class KitAiRule(KitOut):
    id: int
    name: str
    trigger: str
    trigger_label: str
    condition: _Condition
    purpose: str
    purpose_label: str
    action: str
    action_label: str
    mode: _Mode
    scopes: list[str]
    enabled: bool
    owner: str
    version: int
    runs_7d: int
    auto_7d: int
    pending: int
    failed_7d: int
    updated_at: _DateTime


class KitAiRules(KitOut):
    data: list[KitAiRule]


class KitAiRuleRun(KitOut):
    id: str
    event: str
    status: Annotated[str, _enum(list(RuleRun.Status.values))]
    failure: str | None
    ai_run: str | None
    proposal: str | None
    attempts: int
    created_at: _DateTime
    finished_at: _OptionalDateTime


class KitAiRuleRuns(KitOut):
    data: list[KitAiRuleRun]


class KitAiConnection(KitOut):
    kind: str
    name: str
    status: str
    scopes: list[str]
    detail: dict[str, Any]
    label: str
    kind_label: str
    status_label: str
    abilities: list[str]


class KitAiConnections(KitOut):
    data: list[KitAiConnection]


def run_json(run: AiRun) -> dict[str, object]:
    return {
        "id": run.pk,
        "purpose": run.purpose,
        "prompt_version": None
        if run.prompt_version is None
        else {"key": run.prompt_version.key, "version": run.prompt_version.version},
        "provider": run.provider,
        "model": run.model,
        "input_ref": run.input_ref,
        "input_digest": run.input_digest,
        "output": run.output,
        "usage": run.usage,
        "cost_usd": str(run.cost_usd),
        **_krw_of("cost_krw", run.cost_usd),
        "latency_ms": run.latency_ms,
        "status": run.status,
        "error": run.error,
        "principal_kind": run.principal_kind,
        "fallback_from": run.fallback_from_id,
        "created_at": run.created_at.isoformat(),
    }


def _krw_of(name: str, usd: Decimal) -> dict[str, str]:
    """표시용 원화 칸 — `USAGE["DISPLAY_KRW_PER_USD"]` 가 있을 때만."""
    rate = display_krw_per_usd()
    if rate is None:
        return {}
    return {name: krw(usd, rate)}


def _usd(micro: int) -> Decimal:
    return (Decimal(micro) / MICRO).quantize(_STEP)


def budget_json() -> dict[str, object]:
    """이번 달 한도·사용·예약 — 규칙 `ai.monthly.cost` 의 카운터(USD). 규칙을 테넌트가 껐으면
    `limit_usd` 는 null. 원화 칸은 `USAGE["DISPLAY_KRW_PER_USD"]` 가 있을 때만(표시용)."""
    from sandcorp_kit.usage import limits
    from sandcorp_kit.usage.models import UsageCounter

    moment = now()
    entry = limits.effective(MONTHLY_COST_RULE)
    window = window_of(entry.rule.window, moment)
    row = UsageCounter.objects.filter(
        rule_key=MONTHLY_COST_RULE, scope_key=NONE_KEY, window_key=window.key
    ).first()
    limit = _usd(entry.rule.limit) if entry.enabled else None
    spent = _usd(0 if row is None else row.used)
    reserved = _usd(0 if row is None else row.reserved)
    return {
        "month": budget.month_of(moment),
        "limit_usd": None if limit is None else str(limit),
        "spent_usd": str(spent),
        "reserved_usd": str(reserved),
        **({} if limit is None else _krw_of("limit_krw", limit)),
        **_krw_of("spent_krw", spent),
        **_krw_of("reserved_krw", reserved),
    }


def rule_json(rule: Rule, stats: rules.Stats) -> dict[str, object]:
    return {
        "id": rule.pk,
        "name": rule.name,
        "trigger": rule.trigger,
        "trigger_label": label(rule.trigger),
        "condition": rule.condition,
        "purpose": rule.purpose,
        "purpose_label": label(rule.purpose),
        "action": rule.action_key,
        "action_label": action_label(rule.action_key),
        "mode": rule.mode,
        "scopes": rule.scopes,
        "enabled": rule.enabled,
        "owner": rule.owner,
        "version": rule.version,
        **stats,
        "updated_at": rule.updated_at.isoformat(),
    }


def rule_run_json(run: RuleRun) -> dict[str, object]:
    return {
        "id": run.pk,
        "event": run.event,
        "status": run.status,
        "failure": run.failure or None,
        "ai_run": run.ai_run_id,
        "proposal": run.proposal_id,
        "attempts": run.attempts,
        "created_at": run.created_at.isoformat(),
        "finished_at": None if run.finished_at is None else run.finished_at.isoformat(),
    }


def _require_recent(request: HttpRequest, principal: Principal) -> None:
    """세션 주체면 최근 인증을 요구한다. 토큰 주체는 서비스가 `session_required` 로 거부한다."""
    if principal.iss == SESSION_ISSUER:
        from sandcorp_kit.auth.session import require_recent_auth

        require_recent_auth(request)


def router(principal_of: PrincipalOf) -> Router:
    routes = kit_router("kit-ai")
    tenant = headers(TENANT_HEADER)

    def who(request: HttpRequest) -> Principal:
        return request.auth  # type: ignore[attr-defined, no-any-return]  # `auth` 결과

    def reader(request: HttpRequest) -> Principal:
        principal = principal_of(request)
        require(principal, READ_SCOPE)
        return principal

    def approver(request: HttpRequest) -> Principal:
        principal = principal_of(request)
        require(principal, queue.DECIDE_SCOPE)
        return principal

    def decider(request: HttpRequest) -> Principal:
        # 본문보다 먼저. 스코프·자기 결정은 서비스가 본다.
        principal = principal_of(request)
        _require_recent(request, principal)
        return principal

    @routes.get(
        "runs",
        auth=reader,
        throttle=[],
        response={200: KitAiRuns, **errors(401, 403)},
        operation_id="listAiRuns",
        url_name="kit-ai-runs",
        summary="최근 실행 50건(새것부터)",
        openapi_extra=tenant,
    )
    def runs(request: HttpRequest, query: Query[KitAiRunsQuery]) -> dict[str, object]:
        found = AiRun.objects.select_related("prompt_version").order_by("-created_at", "-id")
        if query.purpose:
            found = found.filter(purpose=query.purpose)
        if query.status:
            found = found.filter(status=query.status)
        return {"data": [run_json(run) for run in found[:50]]}

    @routes.get(
        "budget",
        auth=reader,
        throttle=[],
        response={200: KitAiBudget, **errors(401, 403)},
        operation_id="getAiBudget",
        url_name="kit-ai-budget",
        summary="이번 달 한도·사용·예약",
        openapi_extra=tenant,
    )
    def month_budget(request: HttpRequest) -> dict[str, object]:
        return budget_json()

    @routes.get(
        "proposals",
        auth=approver,
        throttle=[],
        response={200: KitAiProposals, **errors(400, 401, 403)},
        operation_id="listProposals",
        url_name="kit-ai-proposals",
        summary="제안 50건(새것부터)",
        openapi_extra=tenant,
    )
    def proposals(request: HttpRequest, query: Query[KitAiProposalsQuery]) -> dict[str, object]:
        found = Proposal.objects.order_by("-created_at", "-id")
        if query.status:
            found = found.filter(status=query.status)
        return {"data": [proposal_json(p) for p in found[:50]]}

    @routes.post(
        "proposals/{proposal_id}/approve",
        auth=decider,
        throttle=[],
        response={200: KitAiProposal, **errors(400, 401, 403, 404, 409)},
        operation_id="approveProposal",
        url_name="kit-ai-proposal-approve",
        summary="승인하고 바로 실행",
        openapi_extra=tenant,
    )
    def approve(
        request: HttpRequest,
        proposal_id: str,
        payload: JsonBody[KitAiProposalApproveIn] = object_body(),
    ) -> dict[str, object]:
        done = queue.approve(
            who(request),
            proposal_id,
            draft_text=payload.draft_text,
            version=payload.version,
            note=payload.note or "",
        )
        return proposal_json(done)

    @routes.post(
        "proposals/{proposal_id}/reject",
        auth=decider,
        throttle=[],
        response={200: KitAiProposal, **errors(400, 401, 403, 404, 409)},
        operation_id="rejectProposal",
        url_name="kit-ai-proposal-reject",
        summary="반려",
        openapi_extra=tenant,
    )
    def reject(
        request: HttpRequest,
        proposal_id: str,
        payload: JsonBody[KitAiProposalRejectIn] = object_body(),
    ) -> dict[str, object]:
        done = queue.reject(who(request), proposal_id, note=payload.note, version=payload.version)
        return proposal_json(done)

    @routes.get(
        "rules",
        auth=reader,
        throttle=[],
        response={200: KitAiRules, **errors(401, 403)},
        operation_id="listRules",
        url_name="kit-ai-rules",
        summary="규칙과 7일 집계(이름 순)",
        openapi_extra=tenant,
    )
    def rule_list(request: HttpRequest) -> dict[str, object]:
        found = Rule.objects.order_by("name", "pk")
        return {"data": [rule_json(r, s) for r, s in rules.with_stats(found)]}

    @routes.patch(
        "rules/{int:rule_id}",
        auth=principal_of,
        throttle=[],
        response={200: KitAiRule, **errors(400, 401, 403, 404, 409)},
        operation_id="setRule",
        url_name="kit-ai-rule",
        summary="켜기/끄기·mode 바꾸기",
        openapi_extra=tenant,
    )
    def rule_detail(
        request: HttpRequest, rule_id: int, payload: JsonBody[KitAiRulePatchIn] = object_body()
    ) -> dict[str, object]:
        # 순서(#302 「조건부 연산」): 모르는 키·타입(Schema) → auto 면 최근 인증 → `version` 타입.
        principal = who(request)
        if payload.mode == Rule.Mode.AUTO:
            _require_recent(request, principal)
        version = payload.version
        if version is not None and (not isinstance(version, int) or isinstance(version, bool)):
            raise InvalidArgs("version 은 정수다", fields={"version": ["invalid"]})
        rule = rules.set_rule(
            principal, rule_id, enabled=payload.enabled, mode=payload.mode, version=version
        )
        [(rule, stats)] = rules.with_stats(Rule.objects.filter(pk=rule.pk))
        return rule_json(rule, stats)

    @routes.get(
        "rules/{int:rule_id}/runs",
        auth=reader,
        throttle=[],
        response={200: KitAiRuleRuns, **errors(401, 403, 404)},
        operation_id="listRuleRuns",
        url_name="kit-ai-rule-runs",
        summary="걸림 50건(새것부터)",
        openapi_extra=tenant,
    )
    def rule_runs(request: HttpRequest, rule_id: int) -> dict[str, object]:
        rule = rules.load(rule_id)
        found = RuleRun.objects.filter(rule=rule).order_by("-created_at", "-pk")
        return {"data": [rule_run_json(r) for r in found[:50]]}

    @routes.get(
        "connections",
        auth=reader,
        throttle=[],
        response={200: KitAiConnections, **errors(401, 403)},
        operation_id="listConnections",
        url_name="kit-ai-connections",
        summary="MCP 연결·알림·AI 어댑터와 권한 범위",
        openapi_extra=tenant,
    )
    def connections(request: HttpRequest) -> dict[str, object]:
        return {"data": list_connections()}

    return seal(routes)
