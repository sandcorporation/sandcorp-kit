"""시스템 점검 — 용도 경로의 제공자·단가(spec/modules/ai.md 「설정」).

제공자 이름은 Slot `ai.provider` 의 어댑터 이름표·설정 `SLOTS` 로 안다(고정 집합 없음).
이름이 가리키는 바인딩의 구조·정책(`DEMO_MODE`·「fake 허용」)은
코어 점검 `kit_core.E151`·`E152` 가 본다
(`used_keys` — WSGI 기동 검사도 같다).
"""

from collections.abc import Mapping, Sequence
from typing import cast

from django.apps import AppConfig
from django.core.checks import CheckMessage, Error, register

from sandcorp_kit.ai.budget import ai_settings
from sandcorp_kit.ai.slots import llm_provider
from sandcorp_kit.core.ext import SlotMisconfigured, UnknownKey
from sandcorp_kit.core.ext.boundary import choose


def _known(provider: str) -> bool:
    try:
        choose(llm_provider, provider)
    except UnknownKey:
        return False
    except SlotMisconfigured:
        return True  # 이름은 안다 — 바인딩 문제는 kit_core.E151 이 알린다
    return True


@register()
def check_routes(app_configs: Sequence[AppConfig] | None, **kwargs: object) -> list[CheckMessage]:
    errors: list[CheckMessage] = []
    routes = cast(Mapping[str, Sequence[str]], ai_settings().get("ROUTES", {}))
    prices = cast(Mapping[str, object], ai_settings().get("PRICES", {}))
    for purpose, names in routes.items():
        for name in names:
            provider = name.partition(":")[0]
            if not _known(provider):
                errors.append(
                    Error(f"AI 경로 {purpose}: 모르는 제공자 {provider}", id="kit_ai.E001")
                )
            if name not in prices:
                errors.append(Error(f"AI 경로 {purpose}: 단가 없음 {name}", id="kit_ai.E002"))
    return errors


@register()
def check_approval_tools(
    app_configs: Sequence[AppConfig] | None, **kwargs: object
) -> list[CheckMessage]:
    """MCP `approval="human"` 도구마다 동작이 등록돼 있고 스코프가 같아야 한다."""
    from django.apps import apps

    if not apps.is_installed("sandcorp_kit.mcp"):
        return []
    from sandcorp_kit.ai import actions
    from sandcorp_kit.mcp.registry import all_tools

    errors: list[CheckMessage] = []
    for entry in all_tools():
        if entry.approval is None:
            continue
        try:
            act = actions.find(entry.action)
        except actions.UnknownAction:
            errors.append(
                Error(f"MCP 도구 {entry.name}: 모르는 동작 {entry.action}", id="kit_ai.E003")
            )
            continue
        if act.scope != entry.scope:
            errors.append(
                Error(
                    f"MCP 도구 {entry.name}: 스코프 {entry.scope} ≠ 동작 {act.key} {act.scope}",
                    id="kit_ai.E003",
                )
            )
    return errors
