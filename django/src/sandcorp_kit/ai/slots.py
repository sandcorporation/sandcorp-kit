"""ai 의 Slot(M0.1) — 어댑터 모듈은 import 하지 않는다(이름표는 점 경로 문자열)."""

from collections.abc import Mapping, Sequence
from typing import cast

from sandcorp_kit.ai.llm import LlmProvider
from sandcorp_kit.core.ext import SAME_NAME, Slot, Slots


def route_providers() -> list[str]:
    """`AI.ROUTES` 가 부르는 제공자 이름 — 점검·기동·health 가 이 키들의 바인딩도 본다."""
    from sandcorp_kit.ai.budget import ai_settings

    routes = cast(Mapping[str, Sequence[str]], ai_settings().get("ROUTES", {}))
    return sorted({name.partition(":")[0] for names in routes.values() for name in names})


llm_provider: Slot[LlmProvider] = Slot(
    "ai.provider",
    LlmProvider,
    cardinality="keyed",  # 열린 keyed — 키는 제공자 이름(경로 `이름:모델` 의 앞)
    default=SAME_NAME,
    fake="fake",
    adapters={
        "anthropic": "sandcorp_kit.ai.providers.AnthropicProvider",
        "openai": "sandcorp_kit.ai.providers.OpenAIProvider",
        "fake": "sandcorp_kit.ai.providers.FakeProvider",
    },
    used_keys=route_providers,
)

SLOTS = Slots("ai", [llm_provider])
