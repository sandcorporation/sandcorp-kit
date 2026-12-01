"""시스템 점검 — `TenantScoped` 모델의 매니저 배치와 설정."""

from collections.abc import Iterable, Sequence

from django.apps import AppConfig, apps
from django.core.checks import CheckMessage, Error, Tags, register
from django.db.models import Model

from sandcorp_kit.core.conf import kit_settings
from sandcorp_kit.core.models import TenantManager, TenantScoped


@register(Tags.models)
def check_tenant_scoped_models(
    app_configs: Sequence[AppConfig] | None = None, **kwargs: object
) -> list[CheckMessage]:
    if app_configs is None:
        return check_models(apps.get_models())
    return check_models(m for c in app_configs for m in c.get_models())


def check_models(models: Iterable[type[Model]]) -> list[CheckMessage]:
    errors: list[CheckMessage] = []
    for model in models:
        if not issubclass(model, TenantScoped):
            continue
        if not isinstance(model._default_manager, TenantManager):
            errors.append(
                Error(
                    "TenantScoped 모델의 기본 매니저가 테넌트로 거르지 않는다.",
                    hint="기본 매니저(첫 매니저)를 TenantManager 로 둔다.",
                    obj=model,
                    id="kit_core.E001",
                )
            )
        plain = [m.name for m in model._meta.managers if not isinstance(m, TenantManager)]
        if plain:
            errors.append(
                Error(
                    f"TenantScoped 모델에 거르지 않는 매니저가 있다: {', '.join(plain)}",
                    hint="매니저는 모두 TenantManager 로 둔다. 우회는 unscoped(reason=…) 로 한다.",
                    obj=model,
                    id="kit_core.E004",
                )
            )
        if isinstance(model._base_manager, TenantManager):  # check_tenancy: allow — 점검만
            errors.append(
                Error(
                    "TenantScoped 모델의 base 매니저가 행을 거른다.",
                    hint="Meta.base_manager_name 을 지운다 — 관계 접근이 불완전해진다.",
                    obj=model,
                    id="kit_core.E002",
                )
            )
    return errors


@register()
def check_settings(
    app_configs: Sequence[AppConfig] | None = None, **kwargs: object
) -> list[CheckMessage]:
    value = kit_settings().get("TENANCY", "single")
    if value in ("single", "multi"):
        return []
    return [
        Error(
            f"SANDCORP_KIT['TENANCY'] 는 single 또는 multi 여야 한다: {value!r}",
            id="kit_core.E003",
        )
    ]
