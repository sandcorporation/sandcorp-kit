"""AI HTTP — `path("kit/ai/", include(ai_urls(<요청 → 주체>)))`.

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

import json
from collections.abc import Callable, Mapping
from decimal import Decimal

from django.http import HttpRequest, JsonResponse
from django.urls import URLPattern, path
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from sandcorp_kit.ai import actions, budget, queue, rules
from sandcorp_kit.ai.connections import connections as list_connections
from sandcorp_kit.ai.labels import label
from sandcorp_kit.ai.models import AiRun, Proposal, Rule, RuleRun
from sandcorp_kit.ai.usage import MONTHLY_COST_RULE
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.errors import InvalidArgs
from sandcorp_kit.core.principal import SESSION_ISSUER, Principal
from sandcorp_kit.perm.check import require
from sandcorp_kit.usage.conf import display_krw_per_usd
from sandcorp_kit.usage.context import NONE_KEY
from sandcorp_kit.usage.windows import window_of

MICRO = Decimal(1_000_000)
_STEP = Decimal("0.000001")
PrincipalOf = Callable[[HttpRequest], Principal]
READ_SCOPE = "ai.read"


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
    from sandcorp_kit.usage.http import krw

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


def action_label(key: str) -> str:
    """설정 `LABELS` → 동작 설명(`description`) → 키."""
    named = label(key)
    if named != key:
        return named
    try:
        return actions.find(key).description or key
    except actions.UnknownAction:
        return key


def proposal_json(proposal: Proposal) -> dict[str, object]:
    try:
        shown = actions.find(proposal.action_key).shown(dict(proposal.payload))
    except actions.UnknownAction:
        shown = None
    return {
        "id": proposal.pk,
        "action": proposal.action_key,
        "action_label": action_label(proposal.action_key),
        "target": {"type": proposal.target_type, "id": proposal.target_id}
        if proposal.target_type
        else None,
        "preview": shown,
        "draft_text": proposal.draft_text,
        "reason": proposal.reason,
        "ai_run": proposal.ai_run_id,
        "ai_draft": proposal.ai_run_id is not None,
        "origin": proposal.origin,
        "rule": proposal.rule_id,
        "requested_by_user": proposal.requested_by_user,
        "requested_via": proposal.requested_via,
        "status": proposal.status,
        "version": proposal.version,
        "decision_kind": proposal.decision_kind or None,
        "decided_by_user": proposal.decided_by_user or None,
        "decided_at": None if proposal.decided_at is None else proposal.decided_at.isoformat(),
        "decision_note": proposal.decision_note,
        "edited": proposal.edited,
        "failure": proposal.failure or None,
        "result": proposal.result,
        "expires_at": proposal.expires_at.isoformat(),
        "created_at": proposal.created_at.isoformat(),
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


def _json(data: Mapping[str, object]) -> JsonResponse:
    return JsonResponse(data, json_dumps_params={"ensure_ascii": False})


def _body(request: HttpRequest, allowed: set[str]) -> Mapping[str, object]:
    try:
        body = json.loads(request.body or b"{}")
    except ValueError as error:
        raise InvalidArgs("JSON 본문이 필요하다") from error
    if not isinstance(body, dict):
        raise InvalidArgs("JSON 객체가 필요하다")
    if unknown := body.keys() - allowed:
        raise InvalidArgs("모르는 키가 있다", fields={k: ["not_allowed"] for k in unknown})
    return body


def _text(body: Mapping[str, object], key: str, *, required: bool = False) -> str | None:
    value = body.get(key)
    if value is None and not required:
        return None
    if not isinstance(value, str):
        raise InvalidArgs(
            f"{key} 는 문자열이다", fields={key: ["required" if value is None else "invalid"]}
        )
    return value


def _version(body: Mapping[str, object]) -> int | None:
    value = body.get("version")
    if value is None:
        return None
    if not isinstance(value, int) or isinstance(value, bool):
        raise InvalidArgs("version 은 정수다", fields={"version": ["invalid"]})
    return value


def _decider(request: HttpRequest, principal_of: PrincipalOf) -> Principal:
    """세션 주체면 최근 인증을 요구한다. 토큰 주체는 서비스가 `session_required` 로 거부한다."""
    principal = principal_of(request)
    if principal.iss == SESSION_ISSUER:
        from sandcorp_kit.auth.session import require_recent_auth

        require_recent_auth(request)
    return principal


def ai_urls(principal_of: PrincipalOf) -> list[URLPattern]:
    @require_GET
    def runs(request: HttpRequest) -> JsonResponse:
        require(principal_of(request), READ_SCOPE)
        found = AiRun.objects.select_related("prompt_version").order_by("-created_at", "-id")
        if purpose := request.GET.get("purpose"):
            found = found.filter(purpose=purpose)
        if status := request.GET.get("status"):
            found = found.filter(status=status)
        return _json({"data": [run_json(run) for run in found[:50]]})

    @require_GET
    def month_budget(request: HttpRequest) -> JsonResponse:
        require(principal_of(request), READ_SCOPE)
        return _json(budget_json())

    @require_GET
    def proposals(request: HttpRequest) -> JsonResponse:
        require(principal_of(request), queue.DECIDE_SCOPE)
        found = Proposal.objects.order_by("-created_at", "-id")
        if status := request.GET.get("filter[status]"):
            if status not in Proposal.Status.values:
                raise InvalidArgs("모르는 상태", fields={"filter[status]": ["invalid"]})
            found = found.filter(status=status)
        return _json({"data": [proposal_json(p) for p in found[:50]]})

    @require_POST
    def approve(request: HttpRequest, proposal_id: str) -> JsonResponse:
        principal = _decider(request, principal_of)
        body = _body(request, {"draft_text", "version", "note"})
        done = queue.approve(
            principal,
            proposal_id,
            draft_text=_text(body, "draft_text"),
            version=_version(body),
            note=_text(body, "note") or "",
        )
        return _json(proposal_json(done))

    @require_POST
    def reject(request: HttpRequest, proposal_id: str) -> JsonResponse:
        principal = _decider(request, principal_of)
        body = _body(request, {"note", "version"})
        note = _text(body, "note", required=True) or ""
        return _json(
            proposal_json(queue.reject(principal, proposal_id, note=note, version=_version(body)))
        )

    @require_GET
    def rule_list(request: HttpRequest) -> JsonResponse:
        require(principal_of(request), READ_SCOPE)
        found = Rule.objects.order_by("name", "pk")
        return _json({"data": [rule_json(r, s) for r, s in rules.with_stats(found)]})

    @require_http_methods(["PATCH"])
    def rule_detail(request: HttpRequest, rule_id: int) -> JsonResponse:
        principal = principal_of(request)
        body = _body(request, {"enabled", "mode", "version"})
        enabled = body.get("enabled")
        if enabled is not None and not isinstance(enabled, bool):
            raise InvalidArgs("enabled 는 참/거짓", fields={"enabled": ["invalid"]})
        mode = _text(body, "mode")
        if mode == Rule.Mode.AUTO and principal.iss == SESSION_ISSUER:
            from sandcorp_kit.auth.session import require_recent_auth

            require_recent_auth(request)
        rule = rules.set_rule(
            principal, rule_id, enabled=enabled, mode=mode, version=_version(body)
        )
        [(rule, stats)] = rules.with_stats(Rule.objects.filter(pk=rule.pk))
        return _json(rule_json(rule, stats))

    @require_GET
    def rule_runs(request: HttpRequest, rule_id: int) -> JsonResponse:
        require(principal_of(request), READ_SCOPE)
        rule = rules.load(rule_id)
        found = RuleRun.objects.filter(rule=rule).order_by("-created_at", "-pk")
        return _json({"data": [rule_run_json(r) for r in found[:50]]})

    @require_GET
    def connections(request: HttpRequest) -> JsonResponse:
        require(principal_of(request), READ_SCOPE)
        return _json({"data": list_connections()})

    return [
        path("runs", runs, name="kit-ai-runs"),
        path("rules", rule_list, name="kit-ai-rules"),
        path("rules/<int:rule_id>", rule_detail, name="kit-ai-rule"),
        path("rules/<int:rule_id>/runs", rule_runs, name="kit-ai-rule-runs"),
        path("connections", connections, name="kit-ai-connections"),
        path("budget", month_budget, name="kit-ai-budget"),
        path("proposals", proposals, name="kit-ai-proposals"),
        path("proposals/<str:proposal_id>/approve", approve, name="kit-ai-proposal-approve"),
        path("proposals/<str:proposal_id>/reject", reject, name="kit-ai-proposal-reject"),
    ]
