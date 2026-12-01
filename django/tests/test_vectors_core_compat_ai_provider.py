"""AI 제공자 해석 보존 벡터(`spec/vectors/core/compat/ai-provider/`) — M0.1 X02.

제공자 이름(anthropic·openai·fake)과 계정 옵션을 그때 코드의 설정 모양으로 바꿔 돌린다.
"""

from __future__ import annotations

from typing import Any

import pytest
from django.core import checks
from django.test import override_settings

from sandcorp_kit.ai import providers
from sandcorp_kit.ai.checks import check_routes
from sandcorp_kit.ai.connections import _ai
from tests.vectors import Case, cases, load

VECTOR = load("core/compat/ai-provider/resolve.json")
NAMES = {
    providers.AnthropicProvider: "anthropic",
    providers.OpenAIProvider: "openai",
    providers.FakeProvider: "fake",
}


def kit(case: Case) -> dict[str, Any]:  # Any: 설정
    ai: dict[str, Any] = {  # Any: 설정
        "ROUTES": case.get("routes", {}),
        "PRICES": case.get("prices", {}),
    }
    if "account" in case:
        ai["PROVIDERS"] = {case["provider"]: dict(case["account"])}
    return {"AI": ai}


@pytest.mark.parametrize("case", cases(VECTOR, {"op", "provider", "account", "routes", "prices"}))
def test_ai_provider_vector(case: Case) -> None:
    expect = case["expect"]
    with override_settings(SANDCORP_KIT=kit(case)):
        if case["op"] == "resolve":
            if expect == {"error": "KeyError"}:
                with pytest.raises(KeyError):
                    providers.provider(case["provider"])
                return
            assert {"adapter": NAMES[type(providers.provider(case["provider"]))]} == expect
        elif case["op"] == "options":
            found = providers.provider(case["provider"])
            assert isinstance(found, providers.AnthropicProvider | providers.OpenAIProvider)
            assert {k: found.options.get(k) for k in expect} == expect
        elif case["op"] == "check":
            ids = [m.id for m in check_routes(None) if isinstance(m, checks.CheckMessage)]
            assert {"ids": ids} == expect
        else:
            got = [
                {
                    "name": c["name"],
                    "status": c["status"],
                    "purposes": c["detail"]["purposes"],
                    "models": c["detail"]["models"],
                }
                for c in _ai()
            ]
            assert {"ai": got} == expect
