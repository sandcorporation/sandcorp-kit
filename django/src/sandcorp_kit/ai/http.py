"""AI HTTP — `path("kit/ai/", include(ai_urls(<요청 → 주체>)))`. 둘 다 스코프 `ai.read`.

| 길 | 뜻 |
|---|---|
| `GET runs?purpose=&status=` | 최근 실행 50건(새것부터) |
| `GET budget` | 이번 달 한도·사용·예약 |
"""

from __future__ import annotations

from collections.abc import Callable

from django.http import HttpRequest, JsonResponse
from django.urls import URLPattern, path
from django.views.decorators.http import require_GET

from sandcorp_kit.ai import budget
from sandcorp_kit.ai.models import AiBudget, AiRun
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.principal import Principal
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


def _json(data: dict[str, object]) -> JsonResponse:
    return JsonResponse(data, json_dumps_params={"ensure_ascii": False})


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

    return [
        path("runs", runs, name="kit-ai-runs"),
        path("budget", month_budget, name="kit-ai-budget"),
    ]
