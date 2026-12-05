"""시스템 점검 — `TenantScoped` 모델의 매니저 배치·설정·오류 code 공유·전이표·상태 관리 화면."""

import functools
import importlib
import pkgutil
from collections.abc import Iterable, Mapping, Sequence
from typing import TYPE_CHECKING, Any, cast

from django.apps import AppConfig, apps
from django.conf import settings as django_settings
from django.core.checks import CheckMessage, Error, Tags, Warning, register
from django.db.models import Model
from django.urls import URLPattern, URLResolver, get_resolver

from sandcorp_kit.core.apimarks import KIT_INSTALLED, KIT_PATH_VIEW
from sandcorp_kit.core.conf import kit_settings
from sandcorp_kit.core.dbfields import unsupported_mysql
from sandcorp_kit.core.errors import kit_error_classes, shared_codes
from sandcorp_kit.core.ext.registry import RegistrySealed
from sandcorp_kit.core.models import TenantManager, TenantScoped
from sandcorp_kit.core.phone import PhoneNumberField

if TYPE_CHECKING:
    from django.contrib.admin.options import BaseModelAdmin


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


# 지금은 읽지 않는 옛 설정 키 — 남아 있으면 경고 없이 무시되므로 점검이 알린다(`kit_core.W181`).
# (구역, 키) → 지금 길. 키를 빼는 변경은 여기에 한 줄을 더한다.
REMOVED_SETTINGS: Mapping[tuple[str, str], str] = {
    ("AUTH", "HTTP_TRANSPORT"): (
        "바깥 HTTP 는 관문 전송기(`core.outbound`)가 하고 시험은 `use_network(...)` 로 바꾼다"
    ),
    ("AI", "PROVIDERS"): "제공자 계정·키는 슬롯 `ai.provider` 바인딩(`manage.py kit_slots`)에 둔다",
    (
        "NOTIFY",
        "CHANNELS",
    ): "채널 어댑터는 슬롯 `notify.channel` 바인딩(`manage.py kit_slots`)에 둔다",
}


@register()
def check_removed_settings(
    app_configs: Sequence[AppConfig] | None = None, **kwargs: object
) -> list[CheckMessage]:
    """`SANDCORP_KIT` 에 남은 옛 설정 키(`kit_core.W181`). 설정만 읽는다."""
    settings = kit_settings()
    found: list[CheckMessage] = []
    for (section, key), now_use in REMOVED_SETTINGS.items():
        value = settings.get(section)
        if isinstance(value, Mapping) and key in value:
            found.append(
                Warning(
                    f"SANDCORP_KIT[{section!r}][{key!r}] 는 더 읽지 않는다 — 경고 없이 무시된다",
                    hint=f"지우고 새 길로: {now_use}.",
                    id="kit_core.W181",
                )
            )
    return found


@register()
def check_error_codes(
    app_configs: Sequence[AppConfig] | None = None, **kwargs: object
) -> list[CheckMessage]:
    """code 하나를 두 클래스가 선언하면 오류 — 「공유 허용」 클래스 쌍만 된다(core.md).
    설치된 앱의 모듈이 봉인 뒤 등록해 불러지지 않으면 그 모듈의 오류 클래스를 볼 수 없다 — E102."""
    late = _import_kit_modules()
    return late + [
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


@register()
def check_state_admin(
    app_configs: Sequence[AppConfig] | None = None, **kwargs: object
) -> list[CheckMessage]:
    """전이표 대상(`MACHINES`·`UNMOVED`)의 관리 화면은 상태 열을 읽기 전용으로 둔다(M0.2 ②)."""
    if not apps.is_installed("django.contrib.admin"):
        return []
    from django.contrib import admin

    return state_admin_problems(admin.site._registry)


def state_admin_problems(
    registry: "Mapping[type[Model], BaseModelAdmin[Any]]",
) -> list[CheckMessage]:
    """관리 화면 등록표에서 상태 열을 고칠 수 있는 대상 모델 — `kit_core.E121`."""
    from sandcorp_kit.core.admin import ReadOnlyAdmin
    from sandcorp_kit.core.ops import GUARDED
    from sandcorp_kit.core.transitions import MACHINES, UNMOVED

    protected: dict[str, set[str]] = {}
    for label, field in [*MACHINES, *UNMOVED.items()]:
        protected.setdefault(label, set()).add(field)
    errors: list[CheckMessage] = []
    for model, model_admin in sorted(registry.items(), key=lambda item: item[0]._meta.label):
        if model._meta.label in GUARDED and not isinstance(model_admin, ReadOnlyAdmin):
            # 열 전부가 보호 열인 모델(운영 설정) — 쓰기 폼 없는 `ReadOnlyAdmin` 만 된다.
            errors.append(
                Error(
                    f"관리 화면 {model._meta.label}: 쓰기 폼이 있다",
                    hint="core.admin.ReadOnlyAdmin 으로 등록한다(값은 update_ops_settings 로만).",
                    obj=model_admin,
                    id="kit_core.E121",
                )
            )
            continue
        editable = sorted(
            protected.get(model._meta.label, set()) - set(model_admin.readonly_fields)
        )
        if editable:
            errors.append(
                Error(
                    f"관리 화면 {model._meta.label}: 상태 열 {', '.join(editable)} 을 고칠 수 있다",
                    hint="readonly_fields 에 두거나 등록하지 않는다(상태는 전이표 간선으로만).",
                    obj=model_admin,
                    id="kit_core.E121",
                )
            )
    return errors


# import 하면 일을 하는 모듈 — WSGI 기동은 import 때 점검을 돌려 구성 오류면 예외를 낸다(check 가
# 오류를 보고하지 못하고 죽는다). 오류 클래스를 두지 않는다.
_IMPORT_SIDE_EFFECTS = frozenset({"sandcorp_kit.core.wsgi", "sandcorp_kit.core.asgi"})


@functools.cache
def _module_names(package: str, path: tuple[str, ...]) -> tuple[str, ...]:
    """앱 패키지 아래 불러 볼 모듈 이름들. 디스크를 훑는 일(`pkgutil.walk_packages`)은 패키지마다
    한 번만 한다 — 점검이 시험·기동마다 여러 번 돌아 매번 훑으면 한 번에 약 20ms 가 들었다(#227).
    설치본의 모듈 목록은 프로세스 동안 바뀌지 않는다.

    전제: 하위 패키지의 `__init__` 은 선택 의존성(extras)을 import 하지 않는다. `walk_packages` 가
    패키지를 import 해 내려가므로 거기서 실패하면 그 아래 모듈이 목록에서 빠진 채 굳는다."""
    return tuple(
        info.name
        for info in pkgutil.walk_packages(list(path), f"{package}.")
        if not any(part in info.name for part in (".migrations", ".management", ".tests"))
        and info.name not in _IMPORT_SIDE_EFFECTS
    )


def _import_kit_modules() -> list[CheckMessage]:
    """설치된 키트 앱의 모듈을 모두 불러 오류 클래스를 빠짐없이 본다.

    깔지 않은 extras 의 모듈은 건너뛴다. 봉인 뒤 기존 등록부에 등록하는 모듈(설치된 앱의 늦은
    등록)은 `kit_core.E102` 로 돌려준다 — 건너뛰면 그 모듈의 오류 code 겹침도 못 본다.
    """
    late: list[CheckMessage] = []
    for config in apps.get_app_configs():
        if not config.name.startswith("sandcorp_kit."):
            continue
        package = importlib.import_module(config.name)
        for name in _module_names(config.name, tuple(package.__path__)):
            try:
                importlib.import_module(name)
            except ModuleNotFoundError as error:
                # 깔지 않은 extras(예: mcp 만 깔고 auth 없음)의 모듈 — 그 오류는 날 수 없다.
                if (error.name or "").split(".")[0] == "sandcorp_kit":
                    raise
            except RegistrySealed as error:
                if error.created:
                    # 설치하지 않은 키트 앱의 등록부를 처음 만드는 모듈(예: jobs 없이 mcp.jobs) —
                    # 적재 때 그 앱이 등록부를 만들지 않았으니 그 모듈의 오류도 날 수 없다.
                    continue
                late.append(
                    Error(
                        f"{name} 이 앱 적재 뒤 등록부 {error.registry!r} 에 등록한다",
                        hint="그 앱의 ready 에서 이 모듈을 import 한다(늦은 등록은 기동마다 다름).",
                        obj=name,
                        id="kit_core.E102",
                    )
                )
    return late


@register(Tags.models)
def check_phone_fields(
    app_configs: Sequence[AppConfig] | None = None, **kwargs: object
) -> list[CheckMessage]:
    if app_configs is None:
        return phone_field_warnings(apps.get_models())
    return phone_field_warnings(m for c in app_configs for m in c.get_models())


def phone_field_warnings(models: Iterable[type[Model]]) -> list[CheckMessage]:
    """`pii="phone"` 인데 `PhoneNumberField` 가 아닌 필드(M0.2 ⑥) — 번호를 `parse` 없이 받는다."""
    return [
        Warning(
            f"{model._meta.label}.{field.name} 은 pii='phone' 인데 PhoneNumberField 가 아니다",
            hint="sandcorp_kit.core.phone.PhoneNumberField 로 바꾼다(바깥 입력을 parse 로 검증).",
            obj=field,
            id="kit_core.W201",
        )
        for model in models
        for field in model._meta.get_fields()
        if getattr(field, "pii", None) == "phone" and not isinstance(field, PhoneNumberField)
    ]


@register(Tags.database)
def check_ops_settings_migrated(
    app_configs: Sequence[AppConfig] | None = None, **kwargs: object
) -> list[CheckMessage]:
    """운영 설정 표·전역 행 — `manage.py check --database default` 로 배포 뒤 돈다.

    `migrate` 도 적용 전에 이 점검을 DB 와 함께 돌리므로 DB 를 본 결과로는 막지 않는다
    (design.md 「check·migrate 전 점검에서는 DB 를 보지 않는다」 — 강제는 `/readyz`·쓰기 409).
    `kit_core` 마이그레이션이 남았으면 `kit_core.W131`, 다 적용했는데 전역 행이 없으면
    `kit_core.W132`(복구는 `kit_ops restore-global` — `migrate` 를 다시 돌려도 행이 안 생긴다),
    DB 에 닿지 못하면 `kit_core.W133`. 배포 점검을 실패로 끝내려면 `--fail-level WARNING`.
    """
    from django.db import connections
    from django.db.migrations.recorder import MigrationRecorder

    from sandcorp_kit.core.health import _kit_core_leaves
    from sandcorp_kit.core.models import GLOBAL_SCOPE, OpsSettings

    errors: list[CheckMessage] = []
    for alias in sorted(cast(Iterable[str], kwargs.get("databases") or [])):
        connection = connections[alias]
        try:
            applied = {
                name
                for app, name in MigrationRecorder(connection).applied_migrations()
                if app == "kit_core"
            }
            pending = sorted(_kit_core_leaves() - applied)
            ok = bool(pending) or (
                OpsSettings._meta.db_table in connection.introspection.table_names()
                and OpsSettings.objects.using(alias).filter(scope_key=GLOBAL_SCOPE).exists()
            )
        except Exception as error:  # DB 에 닿지 못함 — 알리되 migrate 를 막지 않는다
            errors.append(
                Warning(f"{alias}: 운영 설정 표를 읽지 못했다({error})", id="kit_core.W133")
            )
            continue
        if pending:
            errors.append(
                Warning(
                    f"{alias}: kit_core 마이그레이션이 남았다({', '.join(pending)})",
                    hint="migrate 를 적용한다 — 그 전까지 운영 설정은 기본값이고 쓰기는 409 다.",
                    id="kit_core.W131",
                )
            )
        elif not ok:
            errors.append(
                Warning(
                    f"{alias}: 운영 설정 전역 행이 없다 — readyz 503, 운영 설정 쓰기 409",
                    hint="manage.py kit_ops restore-global 로 다시 만든다"
                    "(0003_ops_settings 가 이미 적용돼 migrate 로는 생기지 않는다).",
                    id="kit_core.W132",
                )
            )
    return errors


@register(Tags.database)
def check_mysql_supported(
    app_configs: Sequence[AppConfig] | None = None, **kwargs: object
) -> list[CheckMessage]:
    """MySQL 8.0.17 미만은 지원하지 않는다(`kit_core.E161`).

    외부 식별자 열의 NO PAD 이진 collation 이 없다. `check --database`·`migrate` 가 돌린다.
    점검을 건너뛰어도 `kit_auth.0006` 이 같은 까닭으로 실패한다.
    """
    from django.db import connections

    return mysql_support_errors(
        {alias: connections[alias] for alias in cast(Iterable[str], kwargs.get("databases") or [])}
    )


def mysql_support_errors(connections: Mapping[str, Any]) -> list[CheckMessage]:
    found: list[CheckMessage] = []
    for alias, connection in sorted(connections.items()):
        if connection.vendor != "mysql":
            continue
        try:
            problem = unsupported_mysql(connection)
        except Exception:  # DB 에 닿지 못함 — 닿는 쪽 오류가 따로 알린다(W133)
            continue
        if problem is not None:
            found.append(
                Error(
                    f"{alias}: {problem}",
                    hint="MySQL 8.0.17 이상 또는 MariaDB 10.5 이상으로 올린다.",
                    id="kit_core.E161",
                )
            )
    return found


@register()
def check_mail_guarded(
    app_configs: Sequence[AppConfig] | None = None, **kwargs: object
) -> list[CheckMessage]:
    """메일 연결이 `GuardedBackend` 인가(`kit_core.E141`, M0.2 ⑤). 설정만 읽는다 — DB 를 안 본다."""
    return mail_guard_problems()


def mail_guard_problems() -> list[CheckMessage]:
    import warnings

    from django.conf import settings

    from sandcorp_kit.core.mail import DEFAULT_INNER, GUARDED_BACKEND, inner_backend_path

    hint = (
        f"기본 메일 연결을 {GUARDED_BACKEND} 로 두고 원래 백엔드는 "
        "SANDCORP_KIT['EMAIL_BACKEND'] 에 둔다"
    )
    found: list[tuple[str, str]] = []
    if hasattr(settings, "MAILERS"):
        mailers = cast(Mapping[str, Mapping[str, object]], settings.MAILERS)
        for alias, config in mailers.items():
            found.append((f"MAILERS[{alias!r}]", str(config.get("BACKEND", DEFAULT_INNER))))
    else:
        with warnings.catch_warnings():  # 6.1 의 EMAIL_BACKEND 사용 중단 경고 — 읽기만 한다
            warnings.simplefilter("ignore")
            found.append(("EMAIL_BACKEND", str(settings.EMAIL_BACKEND)))
    errors: list[CheckMessage] = [
        Error(
            f"{where} 가 {path} — 구독자 메일 가드를 거치지 않는다", hint=hint, id="kit_core.E141"
        )
        for where, path in found
        if path != GUARDED_BACKEND
    ]
    if inner_backend_path() == GUARDED_BACKEND:
        errors.append(
            Error(
                "SANDCORP_KIT['EMAIL_BACKEND'] 가 GuardedBackend 자신이다",
                hint=hint,
                id="kit_core.E141",
            )
        )
    return errors


@register()
def check_slots(
    app_configs: Sequence[AppConfig] | None = None, **kwargs: object
) -> list[CheckMessage]:
    """코어 확장 공통 해석 경계 ①–⑤를 설정 바인딩 전부에(M0.1 「검사 표」) — 생성 없이.

    구조 오류는 `kit_core.E151`, 정책(`DEMO_MODE`·「fake 허용」, `check --deploy` 포함)은
    `kit_core.E152`. WSGI·ASGI 기동 검사(`sandcorp_kit.core.wsgi`·`core.asgi`)도 같은 점검을 돈다.
    """
    from sandcorp_kit.core.ext.boundary import problems

    return [
        Error(
            problem.message
            if not problem.slot or problem.message.startswith(problem.slot)
            else f"{problem.slot}: {problem.message}",
            hint=SLOT_HINTS[problem.kind],
            id=SLOT_IDS[problem.kind],
        )
        for problem in problems()
    ]


SLOT_IDS = {"structure": "kit_core.E151", "policy": "kit_core.E152"}
SLOT_HINTS = {
    "structure": "SANDCORP_KIT['SLOTS']·['ADAPTERS'] 와 어댑터 선언을 "
    "spec/modules/core.md 「확장」 "
    "규약대로 고친다",
    "policy": "DEMO_MODE 에서는 fake 어댑터만, fake 는 DEMO_MODE·ALLOW_FAKE(시험은 TESTING)일 "
    "때만 — DEBUG 는 보지 않는다",
}


@register(Tags.models)
def check_encrypted_fields(
    app_configs: Sequence[AppConfig] | None = None, **kwargs: object
) -> list[CheckMessage]:
    """`EncryptedField`·`BlindIndexField` — 라이브러리·키 묶음·짝(privacy.md 「암호화」).

    DB 는 보지 않는다 — 키 묶음의 구조만."""
    from sandcorp_kit.core import crypto
    from sandcorp_kit.core.encfields import BlindIndexField, EncryptedField

    errors: list[CheckMessage] = []
    models = (
        list(apps.get_models())
        if app_configs is None
        else [m for c in app_configs for m in c.get_models()]
    )
    used = [
        m for m in models if any(isinstance(f, EncryptedField) for f in m._meta.concrete_fields)
    ]
    for model in models:
        for field in model._meta.concrete_fields:
            if isinstance(field, BlindIndexField):
                try:
                    source = model._meta.get_field(field.source)
                except Exception:
                    source = None
                if not isinstance(source, EncryptedField):
                    errors.append(
                        Error(
                            f"{model._meta.label}.{field.name}: 블라인드 인덱스의 원본 "
                            f"`{field.source}` 가 EncryptedField 가 아니다",
                            id="kit_core.E171",
                        )
                    )
    if not used:
        return errors
    if not crypto.available():
        errors.append(
            Error(
                "EncryptedField 를 쓰는 모델이 있는데 cryptography 가 없다",
                hint="pip install 'sandcorp-kit[privacy]'",
                id="kit_core.E172",
            )
        )
    try:
        crypto.keys()
    except Exception as error:  # 설정 오류 — 키 값은 메시지에 없다
        errors.append(Error(str(error), id="kit_core.E173"))
    return errors


@register(Tags.urls)
def check_ninja_install(
    app_configs: Sequence[AppConfig] | None = None, **kwargs: object
) -> list[CheckMessage]:
    """키트 Router 를 붙인 `NinjaAPI` 에 `install(api)` 가 없다(`kit_core.E191`)."""
    if not getattr(django_settings, "ROOT_URLCONF", None):
        return []
    missing = sorted(
        {
            str(view.operations[0].api.urls_namespace)
            for view in _kit_path_views(get_resolver())
            if not getattr(view.operations[0].api, KIT_INSTALLED, False)
        }
    )
    return [
        Error(
            f"키트 Router 를 붙인 NinjaAPI({namespace})에 install(api) 가 없다 — "
            "키트 오류가 오류 형식으로 나가지 않는다.",
            hint="from sandcorp_kit.core.api import install 뒤 install(api) 를 부른다.",
            id="kit_core.E191",
        )
        for namespace in missing
    ]


def _kit_path_views(resolver: URLResolver) -> Iterable[Any]:
    for pattern in resolver.url_patterns:
        if isinstance(pattern, URLResolver):
            yield from _kit_path_views(pattern)
        elif isinstance(pattern, URLPattern):
            view = getattr(pattern.callback, KIT_PATH_VIEW, None)
            if view is not None:
                yield view
