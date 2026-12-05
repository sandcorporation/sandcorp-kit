"""설정 점검 — 문의함은 봉인(privacy)·권한(perm)·감사(audit)가 깔려 있어야 한다."""

from collections.abc import Sequence

from django.apps import AppConfig, apps
from django.core import checks


@checks.register(checks.Tags.compatibility)
def check_inquiry(
    app_configs: Sequence[AppConfig] | None = None, **kwargs: object
) -> list[checks.CheckMessage]:
    return [
        checks.Error(
            f"kit_inquiry 는 {name} 앱이 필요하다",
            hint=f"INSTALLED_APPS 에 {name!r} 를 넣는다",
            id="kit_inquiry.E001",
        )
        for name in ("sandcorp_kit.privacy", "sandcorp_kit.perm", "sandcorp_kit.audit")
        if not apps.is_installed(name)
    ]
