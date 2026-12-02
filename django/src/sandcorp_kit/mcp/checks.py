"""시스템 검사 — `MCP["AUDIT_ARGS"]`·`MCP["AUDIT_READ_TOOLS"]` 의 값(mcp.md 「감사」)."""

from __future__ import annotations

from collections.abc import Sequence

from django.apps import AppConfig
from django.core.checks import CheckMessage, Error, register
from django.core.exceptions import ImproperlyConfigured

from sandcorp_kit.mcp import conf


@register()
def check_audit_settings(
    app_configs: Sequence[AppConfig] | None = None, **_: object
) -> list[CheckMessage]:
    found: list[CheckMessage] = []
    try:
        conf.audit_args()
    except ImproperlyConfigured as exc:
        found.append(Error(str(exc), id="kit_mcp.E001"))
    try:
        conf.audit_read_tools()
    except ImproperlyConfigured as exc:
        found.append(Error(str(exc), id="kit_mcp.E002"))
    return found
