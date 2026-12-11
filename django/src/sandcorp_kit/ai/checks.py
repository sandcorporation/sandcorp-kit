"""시스템 점검 — 용도 경로의 제공자·단가(spec/modules/ai.md 「설정」), 옛 월 예산 설정 키(`E301`),
사용량 앱(`E302`).

제공자 이름은 Slot `ai.provider` 의 어댑터 이름표·설정 `SLOTS` 로 안다(고정 집합 없음).
이름이 가리키는 바인딩의 구조·정책(`DEMO_MODE`·「fake 허용」)은
코어 점검 `kit_core.E151`·`E152` 가 본다
(`used_keys` — WSGI 기동 검사도 같다).
"""

from collections.abc import Mapping, Sequence
from typing import cast

from django.apps import AppConfig
from django.core.checks import CheckMessage, Error, register

from sandcorp_kit.ai import federation
from sandcorp_kit.ai.budget import ai_settings
from sandcorp_kit.ai.slots import llm_provider
from sandcorp_kit.core.ext import SlotMisconfigured, UnknownKey
from sandcorp_kit.core.ext.boundary import accounts_of, choose
from sandcorp_kit.usage import pricing

# 월 예산이 사용량 모듈로 옮겨 가며 없어진 `AI` 설정 키와 새 자리.
OLD_KEYS = {
    "PRICES": "SANDCORP_KIT['USAGE']['PRICES'] (단가표)",
    "MONTHLY_LIMIT_KRW": "규칙 ai.monthly.cost — USAGE['RULES'] 의 limit(마이크로달러)·테넌트별 값",
    "KRW_PER_USD": "표시 USAGE['DISPLAY_KRW_PER_USD'], 이전 USAGE['MIGRATE_KRW_PER_USD']",
    "BUDGET_TZ": "USAGE['TZ'] (월 경계)",
}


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
    for purpose, names in routes.items():
        for name in names:
            provider = name.partition(":")[0]
            if not _known(provider):
                errors.append(
                    Error(f"AI 경로 {purpose}: 모르는 제공자 {provider}", id="kit_ai.E001")
                )
            if pricing.price_by_name(name) is None:
                errors.append(
                    Error(
                        f"AI 경로 {purpose}: 단가 없음 {name}",
                        hint="SANDCORP_KIT['USAGE']['PRICES'] 에 넣는다",
                        id="kit_ai.E002",
                    )
                )
    return errors


@register()
def check_anthropic_credentials(
    app_configs: Sequence[AppConfig] | None, **kwargs: object
) -> list[CheckMessage]:
    """anthropic 계정마다 자격 설정 — `API_KEY` 와 `FEDERATION` 은 하나만, `FEDERATION` 은
    `RULE_ID`·`ORGANIZATION_ID`·`IDENTITY`(알려진 `KIND` 와 그 필수 칸)가 있어야 한다.
    값은 메시지에 싣지 않는다."""
    try:
        accounts = accounts_of(llm_provider, "anthropic")
    except SlotMisconfigured:
        return []  # 구조 오류는 kit_core.E151 이 알린다
    errors: list[CheckMessage] = []
    for alias, entry in accounts.items():
        options = entry.get("OPTIONS", {}) if isinstance(entry, Mapping) else {}
        if not isinstance(options, Mapping):
            continue
        for problem in federation.problems(options):
            errors.append(
                Error(
                    f"AI 제공자 anthropic/{alias}: {problem}",
                    hint="spec/modules/ai.md 「FEDERATION」",
                    id="kit_ai.E004",
                )
            )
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


@register()
def check_old_budget_keys(
    app_configs: Sequence[AppConfig] | None, **kwargs: object
) -> list[CheckMessage]:
    """월 예산·단가·환율 설정이 `AI` 에 남아 있으면 알린다(조용히 무시하지 않는다 — 한도가 풀린 줄
    모르고 지나가지 않게)."""
    return [
        Error(
            f"SANDCORP_KIT['AI']['{key}'] 는 없어졌다 — {home}",
            id="kit_ai.E301",
        )
        for key, home in OLD_KEYS.items()
        if key in ai_settings()
    ]


@register()
def check_usage_app(
    app_configs: Sequence[AppConfig] | None, **kwargs: object
) -> list[CheckMessage]:
    """월 예산·단가는 `kit_usage` 에 있다 — 앱이 설치돼 있어야 한다."""
    from django.apps import apps

    if apps.is_installed("sandcorp_kit.usage"):
        return []
    return [
        Error(
            "kit_ai 는 사용량 앱(sandcorp_kit.usage)이 필요하다 — 월 예산·단가를 거기서 센다",
            hint="INSTALLED_APPS 에 'sandcorp_kit.usage' 를 넣는다",
            id="kit_ai.E302",
        )
    ]
