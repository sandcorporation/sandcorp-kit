"""시스템 검사 — `AUDIT` 의 `IP_STORAGE`·`TRUSTED_PROXIES`·`RETENTION`(spec/modules/audit.md)."""

from __future__ import annotations

from collections.abc import Sequence

from django.apps import AppConfig
from django.core.checks import CheckMessage, Error, register
from django.core.exceptions import ImproperlyConfigured

from sandcorp_kit.audit.ip import audit_section, ip_storage, parse_proxies
from sandcorp_kit.audit.retention import retention
from sandcorp_kit.core.errors import KitConfigError


@register()
def check_audit_ip(
    app_configs: Sequence[AppConfig] | None = None, **_: object
) -> list[CheckMessage]:
    found: list[CheckMessage] = []
    try:
        section = audit_section()
    except ImproperlyConfigured as exc:
        return [Error(str(exc), id="kit_audit.E003")]
    try:
        ip_storage()
    except ImproperlyConfigured as exc:
        found.append(Error(str(exc), id="kit_audit.E001"))
    if "TRUSTED_PROXIES" in section:
        try:
            parse_proxies(section["TRUSTED_PROXIES"])
        except ImproperlyConfigured as exc:
            found.append(Error(str(exc), id="kit_audit.E002"))
    try:
        retention()
    except KitConfigError as exc:
        found.append(Error(str(exc), id="kit_audit.E004"))
    return found
