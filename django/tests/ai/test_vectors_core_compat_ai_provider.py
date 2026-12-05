"""AI 제공자 해석 보존 벡터(`spec/vectors/core/compat/ai-provider/`) — M0.1 X02.

제공자 이름(anthropic·openai·fake)과 계정 옵션을 지금 설정 모양(`ADAPTERS["ai.provider"][이름]
["default"]`)으로 바꿔 돌린다. 벡터는 X02 이전 전 코드(`providers.provider`)로 찍었다.
"""

from __future__ import annotations

from typing import Any

import pytest
from django.core import checks
from django.test import override_settings

from sandcorp_kit.ai import providers
from sandcorp_kit.ai.checks import check_routes
from sandcorp_kit.ai.connections import _ai
from sandcorp_kit.ai.slots import llm_provider
from sandcorp_kit.core.ext.testing import accounts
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
    }
    kit: dict[str, Any] = {  # Any: 설정
        "AI": ai,
        "USAGE": {"PRICES": case.get("prices", {})},
    }
    if "account" in case:
        kit["ADAPTERS"] = accounts("ai.provider", {case["provider"]: dict(case["account"])})
    return kit


@pytest.mark.parametrize("case", cases(VECTOR, {"op", "provider", "account", "routes", "prices"}))
def test_ai_provider_vector(case: Case) -> None:
    expect = case["expect"]
    with override_settings(SANDCORP_KIT=kit(case)):
        if case["op"] == "resolve":
            if expect == {"error": "KeyError"}:
                with pytest.raises(KeyError):
                    llm_provider.resolve(case["provider"])
                return
            assert {"adapter": NAMES[type(llm_provider.resolve(case["provider"]))]} == expect
        elif case["op"] == "options":
            found = llm_provider.resolve(case["provider"])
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
