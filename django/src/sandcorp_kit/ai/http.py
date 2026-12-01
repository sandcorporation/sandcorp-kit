"""AI HTTP — `path("kit/ai/", include(ai_urls(<요청 → 주체>)))`.

| 길 | 스코프 | 뜻 |
|---|---|---|
| `GET runs?purpose=&status=` | `ai.read` | 최근 실행 50건(새것부터) |
| `GET budget` | `ai.read` | 이번 달 한도·사용·예약 |
| `GET proposals?filter[status]=pending` | `ai.approve` | 제안 50건(새것부터) |
| `POST proposals/{id}/approve {draft_text?, version?, note?}` | `ai.approve`·동작 | 승인·실행 |
| `POST proposals/{id}/reject {note, version?}` | `ai.approve` | 반려 |

결정(approve·reject)은 키트 웹 세션 + 최근 인증(10분)만 — Bearer 토큰은 403 `session_required`.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping

from django.http import HttpRequest, JsonResponse
from django.urls import URLPattern, path
from django.views.decorators.http import require_GET, require_POST

from sandcorp_kit.ai import actions, budget, queue
from sandcorp_kit.ai.models import AiBudget, AiRun, Proposal
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.errors import InvalidArgs
from sandcorp_kit.core.principal import SESSION_ISSUER, Principal
from sandcorp_kit.perm.check import require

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
        "cost_krw": str(run.cost_krw),
        "latency_ms": run.latency_ms,
        "status": run.status,
        "error": run.error,
        "principal_kind": run.principal_kind,
        "fallback_from": run.fallback_from_id,
        "created_at": run.created_at.isoformat(),
    }


def proposal_json(proposal: Proposal) -> dict[str, object]:
    try:
        shown = actions.find(proposal.action_key).shown(dict(proposal.payload))
    except actions.UnknownAction:
        shown = None
    return {
        "id": proposal.pk,
        "action": proposal.action_key,
        "target": {"type": proposal.target_type, "id": proposal.target_id}
        if proposal.target_type
        else None,
        "preview": shown,
        "draft_text": proposal.draft_text,
        "reason": proposal.reason,
        "ai_run": proposal.ai_run_id,
        "ai_draft": proposal.ai_run_id is not None,
        "origin": proposal.origin,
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
        month = budget.month_of(now())
        row = AiBudget.objects.filter(month=month).first()
        return _json(
            {
                "month": month,
                "limit_krw": str(budget.monthly_limit()),
                "spent_krw": "0" if row is None else str(row.spent),
                "reserved_krw": "0" if row is None else str(row.reserved),
            }
        )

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

    return [
        path("runs", runs, name="kit-ai-runs"),
        path("budget", month_budget, name="kit-ai-budget"),
        path("proposals", proposals, name="kit-ai-proposals"),
        path("proposals/<str:proposal_id>/approve", approve, name="kit-ai-proposal-approve"),
        path("proposals/<str:proposal_id>/reject", reject, name="kit-ai-proposal-reject"),
    ]
