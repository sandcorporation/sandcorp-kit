"""시스템 점검 — `kit_usage.E001`(규칙 선언, spec/modules/usage.md 「한도 규칙」)."""

from __future__ import annotations

from collections.abc import Sequence

from django.apps import AppConfig
from django.core.checks import CheckMessage, Error, register

from sandcorp_kit.usage.rules import load


@register()
def check_rules(app_configs: Sequence[AppConfig] | None, **kwargs: object) -> list[CheckMessage]:
    """범위·측정값·창·모드·입구 조합, 키 형식·겹침, 글롭 형식."""
    _, found = load()
    return [Error(message, id="kit_usage.E001") for message in found]
