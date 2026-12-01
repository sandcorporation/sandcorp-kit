"""`SANDCORP_KIT` 설정 읽기. 시험이 `override_settings` 로 바꿀 수 있게 부를 때마다 읽는다."""

from collections.abc import Mapping
from typing import Literal, cast

from django.conf import settings

Tenancy = Literal["single", "multi"]

DEFAULT_TENANT_RESOLVERS = (
    "sandcorp_kit.core.tenancy.from_token_claim",
    "sandcorp_kit.core.tenancy.from_header",
    "sandcorp_kit.core.tenancy.from_subdomain",
)


def kit_settings() -> Mapping[str, object]:
    value = getattr(settings, "SANDCORP_KIT", {})
    return cast(Mapping[str, object], value)


def tenancy() -> Tenancy:
    value = kit_settings().get("TENANCY", "single")
    if value not in ("single", "multi"):
        raise ValueError(f"SANDCORP_KIT['TENANCY'] 는 single 또는 multi: {value!r}")
    return value


def tenant_resolvers() -> tuple[str, ...]:
    value = kit_settings().get("TENANT_RESOLVERS", DEFAULT_TENANT_RESOLVERS)
    return tuple(cast(list[str] | tuple[str, ...], value))


def tenant_domain() -> str | None:
    """서브도메인 해석의 바탕 도메인. 없으면 서브도메인 해석기는 아무것도 내지 않는다."""
    value = kit_settings().get("TENANT_DOMAIN")
    return str(value).lower().lstrip(".") if value else None
