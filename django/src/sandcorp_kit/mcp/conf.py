"""`SANDCORP_KIT["MCP"]` 읽기(spec/modules/mcp.md 「설정」). 부를 때마다 읽는다."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import cast

from django.core.exceptions import ImproperlyConfigured
from django.utils.module_loading import import_string

from sandcorp_kit.core.conf import kit_settings

MAX_BODY = 1024 * 1024


def mcp_section() -> Mapping[str, object]:
    return cast(Mapping[str, object], kit_settings().get("MCP", {}))


def resource() -> str:
    """이 MCP 서버의 정규 URI(RFC 8707). 토큰 `aud` 가 정확히 이것이어야 한다."""
    value = mcp_section().get("RESOURCE")
    if not isinstance(value, str) or not value.startswith(("https://", "http://")):
        raise ImproperlyConfigured("SANDCORP_KIT['MCP']['RESOURCE'] 가 없다")
    return value


def allowed_origins() -> frozenset[str]:
    return frozenset(str(o) for o in cast(Sequence[str], mcp_section().get("ALLOWED_ORIGINS", [])))


def server_info() -> dict[str, str]:
    section = mcp_section()
    return {
        "name": str(section.get("SERVER_NAME", "sandcorp-kit")),
        "version": str(section.get("SERVER_VERSION", "0.1.0")),
    }


def instructions() -> str:
    return str(mcp_section().get("INSTRUCTIONS", ""))


def result_serializer() -> Callable[[object], object] | None:
    """`RESULT_SERIALIZER`(점 경로) — 도구 반환값을 JSON 값으로 바꾸는 함수. 없으면 그대로."""
    path = mcp_section().get("RESULT_SERIALIZER")
    if not path:
        return None
    return cast(Callable[[object], object], import_string(str(path)))
