"""`SANDCORP_KIT["MCP"]` 읽기(spec/modules/mcp.md 「설정」). 부를 때마다 읽는다."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractContextManager
from importlib import import_module
from typing import TYPE_CHECKING, cast

from django.core.exceptions import ImproperlyConfigured
from django.utils.module_loading import import_string

from sandcorp_kit.core import ids
from sandcorp_kit.core.conf import kit_settings
from sandcorp_kit.core.override import Override

if TYPE_CHECKING:
    from django.http import HttpRequest

    from sandcorp_kit.core.principal import Principal
    from sandcorp_kit.mcp.call_audit import CallAudit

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


def principal_resolver() -> Callable[[HttpRequest], Principal] | None:
    """`PRINCIPAL_RESOLVER`(점 경로) — 요청에서 주체를 만드는 함수 `resolve(request) -> Principal`.
    없으면 None(키트 Bearer 경로). 점 경로가 틀리거나 부를 수 없는 값이면 설정 오류."""
    path = mcp_section().get("PRINCIPAL_RESOLVER")
    if path is None:
        return None
    if not isinstance(path, str) or not path:
        raise ImproperlyConfigured(
            "SANDCORP_KIT['MCP']['PRINCIPAL_RESOLVER'] 는 점 경로 문자열이다"
        )
    try:
        resolver = import_string(path)
    except ImportError as exc:
        raise ImproperlyConfigured(f"MCP PRINCIPAL_RESOLVER 를 읽지 못했다: {path!r}") from exc
    if not callable(resolver):
        raise ImproperlyConfigured(f"MCP PRINCIPAL_RESOLVER 가 함수가 아니다: {path!r}")
    return cast("Callable[[HttpRequest], Principal]", resolver)


def call_audit() -> CallAudit | None:
    """`CALL_AUDIT`(점 경로) — 호출 감사 대체 `begin`·`finish` 한 쌍. 없으면 None(키트 감사 행).
    모듈·객체를 가리킨다(클래스면 인자 없이 만든 인스턴스). 읽지 못하거나 한 쌍이 아니면 설정
    오류."""
    path = mcp_section().get("CALL_AUDIT")
    if path is None:
        return None
    if not isinstance(path, str) or not path:
        raise ImproperlyConfigured("SANDCORP_KIT['MCP']['CALL_AUDIT'] 는 점 경로 문자열이다")
    try:
        target = import_string(path)
    except ImportError:
        try:
            target = import_module(path)  # 모듈 자체(`begin`·`finish` 를 모듈 함수로 둔 경우)
        except ImportError as exc:
            raise ImproperlyConfigured(f"MCP CALL_AUDIT 를 읽지 못했다: {path!r}") from exc
    if isinstance(target, type):
        target = target()
    if not (callable(getattr(target, "begin", None)) and callable(getattr(target, "finish", None))):
        raise ImproperlyConfigured(f"MCP CALL_AUDIT {path!r} 에 begin·finish 가 없다")
    return cast("CallAudit", target)


LIST_VISIBLE = "visible"
LIST_ALL = "all"


def list_policy() -> str:
    """`LIST` — `tools/list` 가 보여 줄 도구. `"visible"`(기본)은 주체의 실효 스코프로 부를 수 있는
    도구만, `"all"` 은 스코프와 무관하게 전부. `tools/call` 의 스코프 검사는 어느 쪽이든 그대로다.
    그 밖의 값은 설정 오류."""
    value = mcp_section().get("LIST", LIST_VISIBLE)
    if value is None:
        return LIST_VISIBLE
    if value not in (LIST_VISIBLE, LIST_ALL):
        raise ImproperlyConfigured(
            "SANDCORP_KIT['MCP']['LIST'] 는 'visible' 또는 'all' 이어야 한다"
        )
    return str(value)


ALL_TOOLS = "all"
NO_TOOLS = "off"
AUDIT_ALL_ARGS = "*"


def audit_args() -> Mapping[str, tuple[str, ...]] | None:
    """`AUDIT_ARGS` — 도구 이름(또는 `"*"`) → 감사에 값을 남길 인자 키. 없으면 None(전체).

    값은 키의 목록이다. 문자열 하나(글자가 키로 읽힌다)·목록 아닌 값·문자열 아닌 키는 설정 오류."""
    value = mcp_section().get("AUDIT_ARGS")
    if value is None:
        return None
    if not isinstance(value, Mapping):
        raise ImproperlyConfigured("SANDCORP_KIT['MCP']['AUDIT_ARGS'] 는 dict 여야 한다")
    parsed: dict[str, tuple[str, ...]] = {}
    for tool_name, keys in value.items():
        if not isinstance(tool_name, str) or not tool_name:
            raise ImproperlyConfigured(
                f"AUDIT_ARGS 의 키는 도구 이름 문자열이어야 한다: {tool_name!r}"
            )
        if isinstance(keys, str) or not isinstance(keys, Sequence):
            raise ImproperlyConfigured(f"AUDIT_ARGS[{tool_name!r}] 는 인자 키 목록이어야 한다")
        if not all(isinstance(key, str) for key in keys):
            raise ImproperlyConfigured(f"AUDIT_ARGS[{tool_name!r}] 의 인자 키는 문자열이어야 한다")
        parsed[tool_name] = tuple(cast(Sequence[str], keys))
    return parsed


def audit_read_tools() -> float:
    """`AUDIT_READ_TOOLS` — 읽기 도구 성공 호출을 감사에 남길 비율. `"all"`(기본)=1, `"off"`=0,
    0 과 1 사이 수는 그 비율(샘플링). 그 밖의 값은 설정 오류."""
    value = mcp_section().get("AUDIT_READ_TOOLS", ALL_TOOLS)
    if value is None or value == ALL_TOOLS:
        return 1.0
    if value == NO_TOOLS:
        return 0.0
    if isinstance(value, bool) or not isinstance(value, int | float) or not 0 <= value <= 1:
        raise ImproperlyConfigured(
            "SANDCORP_KIT['MCP']['AUDIT_READ_TOOLS'] 는 'all'·'off'·0 과 1 사이의 수여야 한다"
        )
    return float(value)


_random: Override[Callable[[], float]] = Override()


def use_random(source: Callable[[], float]) -> AbstractContextManager[Callable[[], float]]:
    """시험이 샘플링 난수원(0 이상 1 미만)을 바꾼다 — 이 안에서만."""
    return _random.use(source)


def sampled(ratio: float) -> bool:
    """`ratio` 비율로 참. 난수원은 `use_random` 으로 바꿀 수 있다."""
    if ratio >= 1:
        return True
    if ratio <= 0:
        return False
    source = _random.current()
    draw = source() if source is not None else int.from_bytes(ids.token_bytes(8)) / 2**64
    return draw < ratio
