"""설정 점검 — SMS·LMS 를 쓰면 등록된 발신번호(`NOTIFY.SENDER`)가 있어야 한다."""

from collections.abc import Mapping, Sequence
from typing import cast

from django.apps import AppConfig
from django.core import checks

from sandcorp_kit.core.conf import kit_settings


@checks.register(checks.Tags.compatibility)
def check_sender(
    app_configs: Sequence[AppConfig] | None = None, **kwargs: object
) -> list[checks.CheckMessage]:
    notify = cast(Mapping[str, object], kit_settings().get("NOTIFY", {}))
    channels = cast(Mapping[str, str], notify.get("CHANNELS", {}))
    texts = "SOLAPI" in notify or bool({"sms", "lms", "alimtalk"} & channels.keys())
    if texts and not notify.get("SENDER"):
        return [
            checks.Error(
                "SMS·LMS 발신번호가 없다",
                hint="SANDCORP_KIT['NOTIFY']['SENDER'] 에 대행사에 등록한 발신번호를 넣는다",
                id="kit_notify.E001",
            )
        ]
    return []
