"""시스템 검사 — `MCP["AUDIT_ARGS"]`·`MCP["AUDIT_READ_TOOLS"]` 의 값과 `AUDIT_ARGS` 의 모르는 도구
이름(mcp.md 「감사」), `PRINCIPAL_RESOLVER`(E003)·`LIST`(E004)·`CALL_AUDIT`(E005)의 값,
`RESOURCE` 경로 밖의 입구(W003)."""

from __future__ import annotations

from collections.abc import Sequence

from django.apps import AppConfig
from django.core.checks import CheckMessage, Error, Warning, register
from django.core.exceptions import ImproperlyConfigured
from django.urls import reverse

from sandcorp_kit.core.reverse import kit_namespaces
from sandcorp_kit.mcp import conf
from sandcorp_kit.mcp.registry import all_tools


@register()
def check_audit_settings(
    app_configs: Sequence[AppConfig] | None = None, **_: object
) -> list[CheckMessage]:
    found: list[CheckMessage] = []
    try:
        limits = conf.audit_args()
    except ImproperlyConfigured as exc:
        found.append(Error(str(exc), id="kit_mcp.E001"))
    else:
        known = {tool.name for tool in all_tools()}
        for name in sorted(set(limits or ()) - known - {conf.AUDIT_ALL_ARGS}):
            msg = f"AUDIT_ARGS 의 도구 {name!r} 가 등록부에 없다 — 오타면 제한 없이 전체가 남는다"
            found.append(Warning(msg, id="kit_mcp.W001"))
    try:
        conf.audit_read_tools()
    except ImproperlyConfigured as exc:
        found.append(Error(str(exc), id="kit_mcp.E002"))
    return found


@register()
def check_principal_resolver(
    app_configs: Sequence[AppConfig] | None = None, **_: object
) -> list[CheckMessage]:
    try:
        conf.principal_resolver()
    except ImproperlyConfigured as exc:
        return [Error(str(exc), id="kit_mcp.E003")]
    return []


@register()
def check_list_policy(
    app_configs: Sequence[AppConfig] | None = None, **_: object
) -> list[CheckMessage]:
    try:
        conf.list_policy()
    except ImproperlyConfigured as exc:
        return [Error(str(exc), id="kit_mcp.E004")]
    return []


@register()
def check_call_audit(
    app_configs: Sequence[AppConfig] | None = None, **_: object
) -> list[CheckMessage]:
    try:
        replacement = conf.call_audit()
    except ImproperlyConfigured as exc:
        return [Error(str(exc), id="kit_mcp.E005")]
    if replacement is not None and "AUDIT_READ_TOOLS" in conf.mcp_section():
        msg = (
            "CALL_AUDIT 가 있으면 AUDIT_READ_TOOLS 는 쓰이지 않는다 — 읽기 도구를 남길지는 "
            "begin 이 정한다(AUDIT_ARGS 는 begin 에 넘기는 인자에 그대로 적용된다)"
        )
        return [Warning(msg, id="kit_mcp.W002")]
    return []


@register()
def check_entry_inside_resource(
    app_configs: Sequence[AppConfig] | None = None, **_: object
) -> list[CheckMessage]:
    """키트 Bearer 경로는 토큰 `aud` 를 요청 경로가 속한 자원(`AUTH["RESOURCES"]` 의 경로 접두)과
    `MCP["RESOURCE"]` 로 가린다 — 입구(`kit-mcp`·`kit-mcp-async`)가 그 경로 밖이면 그 입구의 요청은
    모두 401 이다. 해석기를 쓰면 `aud` 를 보지 않으므로 검사하지 않는다."""
    from sandcorp_kit.auth.issuer import resource_for_path

    try:
        if conf.principal_resolver() is not None:
            return []
        resource = conf.resource()
    except ImproperlyConfigured:
        return []  # 값 검사는 요청 때·다른 검사가 맡는다
    found: list[CheckMessage] = []
    entries = [  # 안 단 입구는 비고, 여러 번 달면 달린 네임스페이스마다
        (name, reverse(f"{namespace}:{name}" if namespace else name))
        for name in ("kit-mcp", "kit-mcp-async")
        for namespace in kit_namespaces(name)
    ]
    for name, route in entries:
        if resource_for_path(route) != resource:
            msg = (
                f"MCP 입구 {name!r}({route})가 RESOURCE({resource}) 경로 밖이다 — "
                "토큰 aud 가 맞지 않아 이 입구의 요청은 모두 401 이다"
            )
            found.append(Warning(msg, id="kit_mcp.W003"))
    return found
