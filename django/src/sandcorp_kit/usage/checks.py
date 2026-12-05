"""시스템 점검 — `kit_usage.E001`(규칙 선언)·`E002`(캐시 길)·`E003`(HTTP 경로 표)·`E004`(표시 환율)
·`E005`(단가표)(spec/modules/usage.md)."""

from __future__ import annotations

from collections.abc import Sequence

from django.apps import AppConfig
from django.conf import settings
from django.core.checks import CheckMessage, Error, register
from django.core.exceptions import ImproperlyConfigured

from sandcorp_kit.core.state import conf as state_conf
from sandcorp_kit.usage import pricing, routes
from sandcorp_kit.usage.conf import (
    BACKEND_CACHE,
    REQUESTS_BACKENDS,
    display_krw_per_usd,
    usage_settings,
)
from sandcorp_kit.usage.rules import load


@register()
def check_rules(app_configs: Sequence[AppConfig] | None, **kwargs: object) -> list[CheckMessage]:
    """범위·측정값·창·모드·입구 조합, 키 형식·겹침, 글롭 형식."""
    _, found = load()
    return [Error(message, id="kit_usage.E001") for message in found]


@register()
def check_requests_backend(
    app_configs: Sequence[AppConfig] | None, **kwargs: object
) -> list[CheckMessage]:
    """`REQUESTS_BACKEND` 는 `db`·`cache`. `cache` 는 공유 백엔드(`redis`)에서만 — 프로세스 안
    `memory` 는 `DEBUG` 에서만, `db` 는 캐시 길의 뜻(DB 를 안 건드림)이 없어 거절한다."""
    value = usage_settings().get("REQUESTS_BACKEND", "db")
    if value not in REQUESTS_BACKENDS:
        return [
            Error(
                f"USAGE['REQUESTS_BACKEND'] 는 {'·'.join(REQUESTS_BACKENDS)} 중 하나: {value!r}",
                id="kit_usage.E002",
            )
        ]
    if value != BACKEND_CACHE:
        return []
    try:
        backend = state_conf.backend_for("cache")
    except ImproperlyConfigured:
        return []  # 상태 백엔드 설정 자체의 오류는 kit_core.E20x 가 알린다
    if backend == "redis" or (backend == "memory" and settings.DEBUG):
        return []
    return [
        Error(
            f"REQUESTS_BACKEND=cache 는 공유 캐시가 필요하다 — 상태 백엔드 cache 가 {backend}",
            hint="KIT_STATE_BACKENDS={'cache': 'redis'} (프로세스 안 memory 는 DEBUG 에서만)",
            id="kit_usage.E002",
        )
    ]


@register()
def check_routes(app_configs: Sequence[AppConfig] | None, **kwargs: object) -> list[CheckMessage]:
    """경로 표 항목의 칸·`prefix`·`keys` 출처."""
    return [Error(message, id="kit_usage.E003") for message in routes.table_problems()]


@register()
def check_display_rate(
    app_configs: Sequence[AppConfig] | None, **kwargs: object
) -> list[CheckMessage]:
    """`DISPLAY_KRW_PER_USD` 는 설정했다면 0 보다 큰 수 — 표시용 환율일 뿐이다."""
    if "DISPLAY_KRW_PER_USD" not in usage_settings() or display_krw_per_usd() is not None:
        return []
    value = usage_settings()["DISPLAY_KRW_PER_USD"]
    return [Error(f"USAGE['DISPLAY_KRW_PER_USD'] 는 0 보다 큰 수: {value!r}", id="kit_usage.E004")]


@register()
def check_prices(app_configs: Sequence[AppConfig] | None, **kwargs: object) -> list[CheckMessage]:
    """`PRICES` 항목은 `input`·`output`(·`cached`) 모두 유한한 0 이상의 수 — 음수·NaN·무한대는
    정산 뒤 `used` 를 거꾸로 돌린다."""
    return [Error(message, id="kit_usage.E005") for message in pricing.table_problems()]
