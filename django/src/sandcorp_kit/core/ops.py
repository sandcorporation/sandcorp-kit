"""운영 설정 등록부 — 선언·저장·쓰기(spec/modules/core.md 「운영 설정」, M0.2 ④).

운영 설정은 **업무 정책값**이다 — 어느 환경에서 돌든 같아야 하고, 운영자가 재배포 없이 바꾸며,
누가 언제 무엇을 무엇으로 바꿨는지 남는다. 배포 설정(`SANDCORP_KIT`)과 겹치지 않는다.

    CANCEL_HOURS = ops_setting("booking.cancel_deadline_hours", Int(0, 168), default=24,
                               scope="tenant", label="예약 취소 마감(시간 전)")

선언은 앱의 `ops.py` 에 둔다(앱 적재 때 모은다 — `OPS`). 값 쓰기는 `update_ops_settings` 하나와
데이터 마이그레이션의 `migrate_values` 뿐이다. 두 모델의 직접 ORM 쓰기는 상태 쓰기 검사기
(`tools/check_transitions.py` — `GUARDED`)가 막는다.
"""

from __future__ import annotations

import logging
import re
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal as _Decimal
from decimal import InvalidOperation
from typing import TYPE_CHECKING, Final, Literal, Protocol

from django.apps import apps as global_apps
from django.db import DEFAULT_DB_ALIAS, IntegrityError, OperationalError, connections, transaction

from sandcorp_kit.core.clock import now
from sandcorp_kit.core.errors import (
    Conflict,
    FeatureUnavailable,
    InvalidArgs,
    KitConfigError,
    NotFound,
    NotPermitted,
    Rejected,
)
from sandcorp_kit.core.integrity import deadlock_as_transient, is_violation
from sandcorp_kit.core.models import GLOBAL_SCOPE, OpsSettingChange, OpsSettings, Tenant
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.core.signals import kit_ops_setting_changed

if TYPE_CHECKING:
    from django.apps.registry import Apps

logger = logging.getLogger("sandcorp_kit.ops")

Scope = Literal["global", "tenant"]
EntryVia = Literal["cli", "migration"]
# JSON 으로 저장하는 값의 모양.
Stored = None | bool | int | str
UPDATE_SCOPE: Final = "kit_settings.update"
UNIQUE_SCOPE_KEY: Final = "kit_core_opssettings_scope_key"

# 상태 쓰기 검사기의 대상 — 두 모델은 열 전부가 보호 열이다(`*`).
GUARDED: Final[dict[str, str]] = {
    "kit_core.OpsSettings": "*",
    "kit_core.OpsSettingChange": "*",
}

_NAME = re.compile(r"[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)+")
# 비밀은 운영 설정으로 선언하지 않는다 — 이름으로 거른다(배포 설정 `SANDCORP_KIT` 에 둔다).
_SECRET = re.compile(
    r"(?:^|[._])(?:secret|password|passwd|token|api_key|private_key|credential)s?(?:$|[._])"
)
_HUMAN_VIA: Final = frozenset({"web", "api"})


# --- 오류 ---
class UnknownSetting(Rejected):
    """등록부 밖 이름. `fields={name: ["unknown_setting"]}`."""

    code = "unknown_setting"
    status = 400


class OpsNotMigrated(Conflict):
    """운영 설정 표·전역 행이 없다(`kit_core` 마이그레이션 전)."""

    code = "ops_not_migrated"
    status = 409


# --- 형식 ---
class Kind(Protocol):
    def clean(self, value: object) -> Stored:
        """`value`(파이썬 값이나 저장 모양)를 검사해 저장 모양으로. 틀리면 `ValueError`."""
        ...

    def describe(self) -> dict[str, Stored]: ...


@dataclass(frozen=True)
class Int:
    min: int
    max: int

    def clean(self, value: object) -> Stored:
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError("invalid_type")
        if not self.min <= value <= self.max:
            raise ValueError("out_of_range")
        return value

    def describe(self) -> dict[str, Stored]:
        return {"type": "int", "min": self.min, "max": self.max}


@dataclass(frozen=True)
class Decimal:
    min: str | int
    max: str | int
    places: int

    def clean(self, value: object) -> Stored:
        if isinstance(value, bool) or not isinstance(value, (str, int, _Decimal)):
            raise ValueError("invalid_type")
        try:
            number = _Decimal(str(value))
        except InvalidOperation as error:
            raise ValueError("invalid_type") from error
        if not number.is_finite():
            raise ValueError("invalid_type")
        exponent = number.as_tuple().exponent
        if isinstance(exponent, int) and -exponent > self.places:
            raise ValueError("out_of_range")
        if not _Decimal(str(self.min)) <= number <= _Decimal(str(self.max)):
            raise ValueError("out_of_range")
        return str(number.quantize(_Decimal(1).scaleb(-self.places)))

    def describe(self) -> dict[str, Stored]:
        return {
            "type": "decimal",
            "min": str(self.min),
            "max": str(self.max),
            "places": self.places,
        }


@dataclass(frozen=True)
class Bool:
    def clean(self, value: object) -> Stored:
        if not isinstance(value, bool):
            raise ValueError("invalid_type")
        return value

    def describe(self) -> dict[str, Stored]:
        return {"type": "bool"}


@dataclass(frozen=True)
class Choice:
    values: tuple[str, ...]

    def clean(self, value: object) -> Stored:
        if not isinstance(value, str):
            raise ValueError("invalid_type")
        if value not in self.values:
            raise ValueError("out_of_range")
        return value

    def describe(self) -> dict[str, Stored]:
        return {"type": "choice", "values": ",".join(self.values)}


@dataclass(frozen=True)
class Text:
    max_len: int

    def clean(self, value: object) -> Stored:
        if not isinstance(value, str):
            raise ValueError("invalid_type")
        if len(value) > self.max_len:
            raise ValueError("out_of_range")
        return value

    def describe(self) -> dict[str, Stored]:
        return {"type": "text", "max_len": self.max_len}


@dataclass(frozen=True)
class Duration:
    """기간. 저장 모양은 정수 초다(파이썬 값은 `timedelta`)."""

    min: timedelta
    max: timedelta

    def clean(self, value: object) -> Stored:
        if isinstance(value, timedelta):
            seconds = value.total_seconds()
        elif isinstance(value, int) and not isinstance(value, bool):
            seconds = float(value)
        else:
            raise ValueError("invalid_type")
        if seconds != int(seconds):
            raise ValueError("invalid_type")
        if not self.min.total_seconds() <= seconds <= self.max.total_seconds():
            raise ValueError("out_of_range")
        return int(seconds)

    def describe(self) -> dict[str, Stored]:
        return {
            "type": "duration",
            "min": int(self.min.total_seconds()),
            "max": int(self.max.total_seconds()),
        }


# --- 선언 ---
@dataclass(frozen=True)
class OpsSetting:
    name: str
    kind: Kind
    default: Stored
    scope: Scope
    label: str
    read_scope: str | None = None


OPS: dict[str, OpsSetting] = {}


def ops_setting(
    name: str,
    kind: Kind,
    *,
    default: object,
    scope: Scope,
    label: str,
    read_scope: str | None = None,
) -> OpsSetting:
    """운영 설정 하나를 선언하고 `OPS` 에 넣는다. 틀린 선언은 설정 오류다."""
    if not _NAME.fullmatch(name):
        raise KitConfigError(f"운영 설정 이름은 `<모듈>.<…>` 소문자: {name!r}")
    if _SECRET.search(name):
        raise KitConfigError(f"비밀은 운영 설정으로 선언할 수 없다(SANDCORP_KIT 에 둔다): {name!r}")
    if scope not in ("global", "tenant"):
        raise KitConfigError(f"{name}: scope 는 global·tenant: {scope!r}")
    if name in OPS:
        raise KitConfigError(f"운영 설정 이름이 겹친다: {name!r}")
    try:
        stored = kind.clean(default)
    except ValueError as error:
        raise KitConfigError(f"{name}: 기본값이 형식에 맞지 않는다({error})") from error
    setting = OpsSetting(name, kind, stored, scope, label, read_scope)
    OPS[name] = setting
    return setting


# --- 신뢰된 쓰기 진입점 ---
_ENTRY_KEY: Final = object()


@dataclass(frozen=True)
class TrustedEntry:
    """`system` 쓰기 행렬을 여는 표지. `trusted_entry()` 로만 만든다."""

    via: EntryVia
    key: object = field(repr=False, compare=False)

    def __post_init__(self) -> None:
        if self.key is not _ENTRY_KEY or self.via not in ("cli", "migration"):
            raise TypeError("TrustedEntry 는 core.ops.trusted_entry() 로만 만든다")


def trusted_entry(via: EntryVia) -> TrustedEntry:
    """관리 명령(`management/commands/`)·데이터 마이그레이션(`migrations/`)만 부른다.

    다른 자리의 호출은 상태 쓰기 검사기(S006)가 실패로 본다 — 워커·작업이 `system` 주체로 돌아도
    운영 설정을 쓰지 못한다.
    """
    return TrustedEntry(via, _ENTRY_KEY)


def system_principal(sub: str, via: EntryVia) -> Principal:
    """관리 명령·마이그레이션의 `system` 주체."""
    return Principal(iss="kit:system", sub=sub, kind="system", via=via, display=sub)


# --- 쓰기 ---
def _perm_installed() -> bool:
    return global_apps.is_installed("sandcorp_kit.perm")


def _audit_installed() -> bool:
    return global_apps.is_installed("sandcorp_kit.audit")


def _authorize(
    principal: Principal,
    names: list[str],
    tenant: Tenant | None,
    entry: TrustedEntry | None,
) -> str:
    """쓰기 행렬(spec 「쓰기 행렬」). 이력에 남길 `via` 를 돌려준다."""
    if isinstance(entry, TrustedEntry) and principal.kind == "system":
        return entry.via
    if principal.kind != "user" or principal.via not in _HUMAN_VIA:
        raise NotPermitted("운영 설정은 사람과 관리 명령만 바꾼다")
    if not _perm_installed():
        raise FeatureUnavailable("perm")
    if tenant is None:
        raise NotPermitted("전역 값은 관리 명령으로만 바꾼다")
    if principal.tenant_id != tenant.pk:
        raise NotFound("테넌트가 없다")
    from sandcorp_kit.perm.check import require

    require(principal, UPDATE_SCOPE)
    for name in names:
        setting = OPS.get(name)
        if setting is not None and setting.read_scope:
            require(principal, setting.read_scope)
    return principal.via


def _clean(values: Mapping[str, object], tenant: Tenant | None) -> dict[str, Stored]:
    unknown = sorted(name for name in values if name not in OPS)
    if unknown:
        raise UnknownSetting(
            f"등록부 밖 이름: {', '.join(unknown)}",
            fields={name: ["unknown_setting"] for name in unknown},
        )
    cleaned: dict[str, Stored] = {}
    errors: dict[str, list[str]] = {}
    for name, value in values.items():
        setting = OPS[name]
        if setting.scope == "global" and tenant is not None:
            errors[name] = ["global_only"]
            continue
        try:
            cleaned[name] = setting.kind.clean(value)
        except ValueError as error:
            errors[name] = [str(error)]
    if errors:
        raise InvalidArgs("운영 설정 값이 틀렸다", fields=errors)
    return cleaned


def _require_migrated(using: str) -> None:
    connection = connections[using]
    tables = set(connection.introspection.table_names())
    if not {OpsSettings._meta.db_table, OpsSettingChange._meta.db_table} <= tables:
        raise OpsNotMigrated("운영 설정 표가 없다 — kit_core 마이그레이션을 적용한다")
    if not OpsSettings.objects.using(using).filter(scope_key=GLOBAL_SCOPE).exists():
        raise OpsNotMigrated("운영 설정 전역 행이 없다 — kit_core 마이그레이션을 적용한다")


def _ensure_row(scope_key: str, tenant: Tenant, using: str) -> None:
    """테넌트 행을 DB 별 upsert 로 보장한다 — 없는 행에 `FOR UPDATE` 를 걸지 않는다."""
    connection = connections[using]
    conflict: dict[str, list[str]] = (
        {"unique_fields": ["scope_key"]}
        if connection.features.supports_update_conflicts_with_target
        else {}
    )
    try:
        with transaction.atomic(using=using):
            manager = OpsSettings.objects.using(using)
            rows = [OpsSettings(scope_key=scope_key, tenant=tenant)]
            manager.bulk_create(  # check_tenancy: allow — 범위 행 하나 upsert(T003)
                rows,
                update_conflicts=True,
                update_fields=["scope_key"],
                **conflict,  # type: ignore[arg-type]  # unique_fields 는 백엔드 능력으로 넣거나 뺀다
            )
    except IntegrityError as error:
        if not is_violation(error, OpsSettings, UNIQUE_SCOPE_KEY):
            raise
        # 같은 범위 행이 이미 있다(경합) — 다음 단계의 잠금이 그 행을 잡는다.


def update_ops_settings(
    principal: Principal,
    values: Mapping[str, object],
    *,
    tenant: Tenant | None,
    reason: str,
    entry: TrustedEntry | None = None,
    using: str = DEFAULT_DB_ALIAS,
) -> OpsSettings:
    """운영 설정 값을 바꾸는 유일한 길(HTTP·관리 명령 모두). 하나라도 틀리면 아무것도 안 바꾼다.

    한 트랜잭션: 테넌트 행 upsert → 범위 행 `FOR UPDATE` → `version+1` → 이력 → 감사 → 신호.
    """
    if not values:
        raise InvalidArgs("바꿀 값이 없다", fields={"values": ["required"]})
    via = _authorize(principal, list(values), tenant, entry)
    cleaned = _clean(values, tenant)
    scope_key = GLOBAL_SCOPE if tenant is None else str(tenant.pk)
    try:
        with transaction.atomic(using=using):
            _require_migrated(using)
            if tenant is not None:
                _ensure_row(scope_key, tenant, using)
            row = OpsSettings.objects.using(using).select_for_update().get(scope_key=scope_key)
            before = dict(row.values)
            changes = {
                name: (before.get(name), value)
                for name, value in sorted(cleaned.items())
                if before.get(name) != value or name not in before
            }
            if not changes:
                return row
            row.values = {**before, **{name: after for name, (_, after) in changes.items()}}
            row.version += 1
            row.save(using=using, update_fields=["values", "version"])
            at = now()
            for name, (old, new) in changes.items():
                OpsSettingChange.objects.using(using).create(
                    scope_key=scope_key,
                    tenant=tenant,
                    name=name,
                    before=old,
                    after=new,
                    actor_user_id=principal.user_id or "",
                    actor_sub=principal.sub,
                    via=via,
                    reason=reason,
                    at=at,
                )
            if _audit_installed():
                from sandcorp_kit.audit.record import record_change

                record_change(
                    "core.ops_setting.update",
                    target_type=OpsSettings._meta.label,
                    target_id=scope_key,
                    changes={name: [old, new] for name, (old, new) in changes.items()},
                    meta={"reason": reason, "via": via, "version": row.version},
                    tenant_id=None if tenant is None else str(tenant.pk),
                    using=using,
                )
            kit_ops_setting_changed.send(
                sender=OpsSettings,
                tenant_id=None if tenant is None else str(tenant.pk),
                changes=changes,
                via=via,
            )
    except OperationalError as error:
        transient = deadlock_as_transient(error)
        if transient is None:
            raise
        raise transient from error
    logger.info(
        "운영 설정 %s 바꿈: %s via=%s actor=%s", scope_key, ",".join(changes), via, principal.sub
    )
    return row


# --- 데이터 마이그레이션 ---
@dataclass(frozen=True)
class Declared:
    """마이그레이션 파일에 고정한 선언(그때 판의 형식·범위). 지금 선언과 무관하게 돈다."""

    kind: Kind
    scope: Scope = "tenant"


def migrate_values(
    apps: Apps,
    values: Mapping[str, object],
    *,
    tenant_slug: str | None = None,
    reason: str,
    declared: Mapping[str, Declared],
    using: str = DEFAULT_DB_ALIAS,
) -> None:
    """데이터 마이그레이션의 쓰기(`migrations/` 모듈에서만 — 검사기 S006). 이력 `via=migration`.

    역사적 모델로 쓰고, 검증은 `declared` 로 한다. 감사는 남기지 않는다(그때 감사 표가 없을 수
    있다 — 이력이 기록이다).
    """
    settings_model = apps.get_model("kit_core", "OpsSettings")
    change_model = apps.get_model("kit_core", "OpsSettingChange")
    tenant_id: str | None = None
    if tenant_slug is not None:
        tenant_model = apps.get_model("kit_core", "Tenant")
        tenant_id = str(tenant_model.objects.using(using).get(slug=tenant_slug).pk)
    cleaned: dict[str, Stored] = {}
    for name, value in values.items():
        fixed = declared.get(name)
        if fixed is None:
            raise KitConfigError(f"migrate_values: declared 에 없는 이름 {name!r}")
        if fixed.scope == "global" and tenant_id is not None:
            raise KitConfigError(f"migrate_values: {name} 은 전역 전용이다")
        try:
            cleaned[name] = fixed.kind.clean(value)
        except ValueError as error:
            raise KitConfigError(f"migrate_values: {name} 값이 틀렸다({error})") from error
    scope_key = GLOBAL_SCOPE if tenant_id is None else tenant_id
    caller = sys._getframe(1).f_globals.get("__name__", "migration")
    with transaction.atomic(using=using):
        row, _ = (
            settings_model.objects.using(using)
            .select_for_update()
            .get_or_create(scope_key=scope_key, defaults={"tenant_id": tenant_id})
        )
        before = dict(row.values)
        row.values = {**before, **cleaned}
        row.version += 1
        row.save(update_fields=["values", "version"])
        at = now()
        for name, new in sorted(cleaned.items()):
            change_model.objects.using(using).create(
                scope_key=scope_key,
                tenant_id=tenant_id,
                name=name,
                before=before.get(name),
                after=new,
                actor_sub=f"migration:{caller}",
                via="migration",
                reason=reason,
                at=at,
            )
