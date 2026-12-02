"""privacy 시스템 점검 — 보관 기간·사유 설정, 개인정보 표시의 짝(spec/modules/privacy.md)."""

from __future__ import annotations

from collections.abc import Sequence

from django.apps import AppConfig, apps
from django.core.checks import CheckMessage, Error, Tags, register

from sandcorp_kit.core.errors import KitConfigError
from sandcorp_kit.core.fields import KIT_FIELDS_ATTR, FieldRules
from sandcorp_kit.privacy import access


@register(Tags.models)
def check_privacy(
    app_configs: Sequence[AppConfig] | None = None, **kwargs: object
) -> list[CheckMessage]:
    messages: list[CheckMessage] = []
    try:
        access.retention()
    except KitConfigError as error:
        messages.append(Error(str(error), id="kit_privacy.E001"))
    if not apps.is_installed("sandcorp_kit.audit"):
        messages.append(Error("privacy 는 audit(kit_audit)가 있어야 한다", id="kit_privacy.E002"))
    for model in apps.get_models():
        rules: FieldRules = getattr(model, KIT_FIELDS_ATTR, {})
        for name, rule in rules.items():
            if rule.pii and rule.secret:
                messages.append(
                    Error(
                        f"{model._meta.label}.{name}: secret 과 pii 는 함께 두지 않는다",
                        hint="secret 은 어떤 출력에도 나가지 않는다 — pii 표시가 필요 없다.",
                        id="kit_privacy.E003",
                    )
                )
    return messages
