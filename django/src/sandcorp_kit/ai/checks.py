"""시스템 점검 — 용도 경로의 제공자·단가(spec/modules/ai.md 「설정」)."""

from collections.abc import Mapping, Sequence
from typing import cast

from django.apps import AppConfig
from django.core.checks import CheckMessage, Error, register

from sandcorp_kit.ai.budget import ai_settings

PROVIDERS = frozenset({"anthropic", "openai", "fake"})


@register()
def check_routes(app_configs: Sequence[AppConfig] | None, **kwargs: object) -> list[CheckMessage]:
    errors: list[CheckMessage] = []
    routes = cast(Mapping[str, Sequence[str]], ai_settings().get("ROUTES", {}))
    prices = cast(Mapping[str, object], ai_settings().get("PRICES", {}))
    for purpose, names in routes.items():
        for name in names:
            provider = name.partition(":")[0]
            if provider not in PROVIDERS:
                errors.append(
                    Error(f"AI 경로 {purpose}: 모르는 제공자 {provider}", id="kit_ai.E001")
                )
            if name not in prices:
                errors.append(Error(f"AI 경로 {purpose}: 단가 없음 {name}", id="kit_ai.E002"))
    return errors
