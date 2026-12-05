"""설정 점검 — privacy·perm·audit 앱이 깔려 있어야 하고, 접수 한도·알림 설정이 맞아야 한다."""

from collections.abc import Mapping, Sequence

from django.apps import AppConfig, apps
from django.core import checks

from sandcorp_kit.core.conf import kit_settings
from sandcorp_kit.inquiry import conf


def _positive(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 1


@checks.register(checks.Tags.compatibility)
def check_inquiry(
    app_configs: Sequence[AppConfig] | None = None, **kwargs: object
) -> list[checks.CheckMessage]:
    found: list[checks.CheckMessage] = [
        checks.Error(
            f"kit_inquiry 는 {name} 앱이 필요하다",
            hint=f"INSTALLED_APPS 에 {name!r} 를 넣는다",
            id="kit_inquiry.E001",
        )
        for name in ("sandcorp_kit.privacy", "sandcorp_kit.perm", "sandcorp_kit.audit")
        if not apps.is_installed(name)
    ]
    wants_notify = bool(conf.reply_template() or conf.notify_template())
    if wants_notify and not apps.is_installed("sandcorp_kit.notify"):
        found.append(
            checks.Error(
                "SANDCORP_KIT['INQUIRY'] 의 REPLY_TEMPLATE·NOTIFY 는 kit_notify 앱이 필요하다",
                hint="INSTALLED_APPS 에 'sandcorp_kit.notify' 를 넣는다",
                id="kit_inquiry.E004",
            )
        )
    limit = conf.section().get("LIMIT", {})
    if not isinstance(limit, Mapping) or not all(
        _positive(limit.get(key, 1)) for key in ("WINDOW", "MAX")
    ):
        found.append(
            checks.Error(
                "SANDCORP_KIT['INQUIRY']['LIMIT'] 의 WINDOW(초)·MAX 는 1 이상의 정수여야 한다",
                id="kit_inquiry.E002",
            )
        )
    elif limit.get("ALLOW_ATOMIC") and not kit_settings().get("TESTING", False):
        found.append(
            checks.Error(
                "SANDCORP_KIT['INQUIRY']['LIMIT']['ALLOW_ATOMIC'] 는 시험 설정에서만 켠다 — "
                "운영에서 켜면 바깥 롤백이 접수 시도 셈을 지워 한도가 무력해진다",
                id="kit_inquiry.E003",
            )
        )
    return found
