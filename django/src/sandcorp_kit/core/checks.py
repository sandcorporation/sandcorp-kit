"""시스템 점검 — `TenantScoped` 모델의 매니저 배치·설정·오류 code 공유."""

import importlib
import pkgutil
from collections.abc import Iterable, Sequence

from django.apps import AppConfig, apps
from django.core.checks import CheckMessage, Error, Tags, register
from django.db.models import Model

from sandcorp_kit.core.conf import kit_settings
from sandcorp_kit.core.errors import kit_error_classes, shared_codes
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


@register()
def check_error_codes(
    app_configs: Sequence[AppConfig] | None = None, **kwargs: object
) -> list[CheckMessage]:
    """code 하나를 두 클래스가 선언하면 오류 — 「공유 허용」 클래스 쌍만 된다(core.md)."""
    _import_kit_modules()
    return [
        Error(
            f"오류 code {code!r} 를 여러 클래스가 선언한다: {', '.join(names)}",
            hint="한 클래스가 선언하고 나머지는 그 하위로 둔다(계약표 「공유 허용」 밖).",
            id="kit_core.E101",
        )
        for code, names in sorted(shared_codes(kit_error_classes()).items())
    ]


@register()
def check_state_machines(
    app_configs: Sequence[AppConfig] | None = None, **kwargs: object
) -> list[CheckMessage]:
    """전이표 선언(`core.transitions.MACHINES`) — 분류 = 열거형, 끝 상태 간선은 manual 만."""
    from sandcorp_kit.core.transitions import MACHINES

    return [
        Error(
            f"전이표 {label}.{field}: {problem}",
            hint="spec/modules/core.md 「상태 전이표」 규약을 따른다.",
            id="kit_core.E111",
        )
        for (label, field), machine in sorted(MACHINES.items())
        for problem in machine.problems()
    ]


def _import_kit_modules() -> None:
    """설치된 키트 앱의 모듈을 모두 불러 오류 클래스를 빠짐없이 본다.

    깔지 않은 extras 의 모듈은 건너뛴다.
    """
    for config in apps.get_app_configs():
        if not config.name.startswith("sandcorp_kit."):
            continue
        package = importlib.import_module(config.name)
        for info in pkgutil.walk_packages(package.__path__, f"{config.name}."):
            if any(part in info.name for part in (".migrations", ".management", ".tests")):
                continue
            try:
                importlib.import_module(info.name)
            except ModuleNotFoundError as error:
                # 깔지 않은 extras(예: mcp 만 깔고 auth 없음)의 모듈 — 그 오류는 날 수 없다.
                if (error.name or "").split(".")[0] == "sandcorp_kit":
                    raise
