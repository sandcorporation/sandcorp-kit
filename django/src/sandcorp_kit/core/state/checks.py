"""상태 백엔드 시스템 점검 — 설정이 잘못되면 시작 때 Error 로 거절한다."""

from __future__ import annotations

from collections.abc import Sequence

from django.apps import AppConfig
from django.core.checks import CheckMessage, Error, register

from sandcorp_kit.core.state import conf


@register()
def check_state_backend(
    app_configs: Sequence[AppConfig] | None = None, **_: object
) -> list[CheckMessage]:
    return [Error(message, id=code) for code, message in conf.problems()]
