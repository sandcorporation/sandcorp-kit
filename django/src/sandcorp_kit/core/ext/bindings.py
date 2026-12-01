"""테넌트 바인딩 저장 `bind()`·`unbind()` 와 DB 바인딩·기록 계정 검사(M0.1 「테넌트 바인딩」).

관리 명령·관리 화면·시험이 모두 이 함수 하나로 `SlotBinding` 을 바꾼다(모델 `clean` 이 아니다).
경계는 `boundary.admit_binding`(①–⑤, 생성 없이). 사람의 입력이므로 거부는 설정 오류가 아니라
`InvalidBinding`(400)·`AccountNotAllowed`(403, 보안 기록)다.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass

from django.apps import apps
from django.db import transaction

from sandcorp_kit.core.clock import now
from sandcorp_kit.core.conf import tenancy
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.ext import boundary
from sandcorp_kit.core.ext.adapter import AccountRef
from sandcorp_kit.core.ext.errors import (
    AccountNotAllowed,
    BindingNotAllowed,
    DemoModeViolation,
    FakeNotAllowed,
    InvalidBinding,
    SingleTenantBinding,
    SlotMisconfigured,
    UnknownAccount,
    UnknownSlot,
)
from sandcorp_kit.core.ext.registry import Registry
from sandcorp_kit.core.ext.slot import Slot, slot_named
from sandcorp_kit.core.models import SlotBinding, Tenant

ACTION = "core.slot_binding.changed"


def _slot(name: str) -> Slot[object]:
    found = slot_named(name)
    if found is None:
        raise InvalidBinding(f"모르는 자리 {name!r}")
    return found


def _audit(tenant: Tenant, row_id: object, before: str | None, after: str | None, via: str) -> None:
    if not apps.is_installed("sandcorp_kit.audit"):
        return
    from sandcorp_kit.audit.record import record_change

    record_change(
        ACTION,
        target_type=SlotBinding._meta.label,
        target_id=row_id,
        changes={"binding": [before, after]},
        meta={"via": via},
        tenant_id=str(tenant.pk),
    )


def bind(
    tenant: Tenant, slot: str, key: str, adapter: str, account: str, *, via: str = "code"
) -> SlotBinding:
    """(테넌트, 자리, 키) → (어댑터, 계정 별칭). 같은 행이 있으면 바꾼다. 감사 `ACTION`.

    단일 테넌트에서는 해석이 테넌트 바인딩을 읽지 않으므로 `SingleTenantBinding`(설정 오류) —
    효과 없는 성공을 답하지 않는다."""
    target = _slot(slot)
    if tenancy() != "multi":
        raise SingleTenantBinding(
            f"{target.name}: 단일 테넌트(TENANCY=single)는 테넌트 바인딩을 읽지 않는다 — "
            "설정 SANDCORP_KIT['SLOTS'] 로 바꾼다"
        )
    try:
        k = target.key_of(key or None) if target.cardinality == "keyed" else ""
        boundary.admit_binding(target, k, adapter, account, tenant)
    except BindingNotAllowed as error:
        _refused(tenant, target.name, adapter, account)
        raise AccountNotAllowed(str(error)) from error
    except (SlotMisconfigured, KeyError) as error:
        raise _invalid(error) from error
    with with_tenant(tenant), transaction.atomic():
        row = SlotBinding.objects.select_for_update().filter(slot=target.name, key=k).first()
        before = None if row is None else f"{row.adapter}/{row.account}"
        if row is None:
            row = SlotBinding(slot=target.name, key=k)
        row.adapter, row.account, row.updated_at = adapter, account, now()
        row.save()
        _audit(tenant, row.pk, before, f"{adapter}/{account}", via)
    return row


def _invalid(error: Exception) -> InvalidBinding:
    """설정 오류 → `invalid_binding`, `fields={"adapter"|"account": [<원래 code>]}`."""
    code = re.sub(r"(?<!^)(?=[A-Z])", "_", type(error).__name__).lower()
    field = "account" if isinstance(error, UnknownAccount) else "adapter"
    return InvalidBinding(str(error), fields={field: [code]})


def unbind(tenant: Tenant, slot: str, key: str = "", *, via: str = "code") -> bool:
    """바인딩을 지운다(그 키는 설정 `SLOTS` 로 떨어진다). 지웠으면 True."""
    target = _slot(slot)
    k = target.key_of(key or None) if target.cardinality == "keyed" else ""
    with with_tenant(tenant), transaction.atomic():
        row = SlotBinding.objects.filter(slot=target.name, key=k).first()
        if row is None:
            return False
        before = f"{row.adapter}/{row.account}"
        row_id = row.pk
        row.delete()
        _audit(tenant, row_id, before, None, via)
    return True


def _refused(
    tenant: Tenant, slot: str, adapter: str, account: str, *, entrance: str = "bind"
) -> None:
    if not apps.is_installed("sandcorp_kit.audit"):
        return
    from sandcorp_kit.audit.security import record_security

    record_security(
        "core.slot.denied",
        "account_not_allowed",
        meta={"slot": slot, "adapter": adapter, "account": account, "entrance": entrance},
        tenant_id=str(tenant.pk),
    )


# --- 미확정 기록 계정 ---


@dataclass(frozen=True, slots=True)
class Pending:
    """미확정 기록 묶음 — (테넌트, 자리, 어댑터, 계정 `ID`)마다 개수. 빈 어댑터·ID 는 미배정."""

    source: str
    tenant_id: str
    slot: str
    adapter: str
    account_id: str
    count: int


@dataclass(frozen=True, slots=True)
class Unassigned:
    """계정을 정하지 못한 기록 — 마이그레이션이 비워 둔 행(`kit_slots unassigned`)."""

    source: str
    tenant_id: str
    slot: str
    key: str
    pk: str


@dataclass(frozen=True, slots=True)
class RecordSource:
    """외부 효과 기록을 가진 모듈이 등록한다(notify: Message·WebhookEndpoint, 결제가 생기면
    Payment·Refund). `assign(tenant, slot, key, ref)` 는 그 테넌트·키의 미배정 행에 계정을 적고
    바꾼 행 수를 돌려준다."""

    pending: Callable[[], Iterable[Pending]]
    unassigned: Callable[[], Iterable[Unassigned]]
    assign: Callable[[Tenant, str, str, AccountRef], int]


RECORDS: Registry[str, RecordSource] = Registry("core.ext.records")


def pending() -> list[Pending]:
    found: list[Pending] = []
    for source in RECORDS.values():
        found.extend(source.pending())
    return sorted(found, key=lambda p: (p.slot, p.adapter, p.account_id, p.tenant_id, p.source))


def unassigned() -> list[Unassigned]:
    found: list[Unassigned] = []
    for source in RECORDS.values():
        found.extend(source.unassigned())
    return sorted(found, key=lambda u: (u.tenant_id, u.slot, u.key, u.source, u.pk))


def assign(
    tenant: Tenant, slot: str, key: str, adapter: str, account: str, *, via: str = "code"
) -> int:
    """미배정 기록(그 테넌트·자리·키)에 계정을 정한다 — `bind()` 와 같은 경계(①–⑤·②).
    감사 `ACTION`(`changes={"assigned": [None, "<어댑터>/<별칭>"]}`, `meta.count`)."""
    target = _slot(slot)
    try:
        k = target.key_of(key or None) if target.cardinality == "keyed" else ""
        ref = boundary.admit_binding(target, k, adapter, account, tenant)
    except BindingNotAllowed as error:
        _refused(tenant, target.name, adapter, account, entrance="assign")
        raise AccountNotAllowed(str(error)) from error
    except (SlotMisconfigured, KeyError) as error:
        raise _invalid(error) from error
    count = 0
    with with_tenant(tenant), transaction.atomic():
        for source in RECORDS.values():
            count += source.assign(tenant, target.name, k, ref)
        if count and apps.is_installed("sandcorp_kit.audit"):
            from sandcorp_kit.audit.record import record_change

            record_change(
                ACTION,
                target_type=SlotBinding._meta.label,
                target_id=f"{target.name}/{k}",
                changes={"assigned": [None, f"{adapter}/{account}"]},
                meta={"via": via, "count": count},
                tenant_id=str(tenant.pk),
            )
    return count


@dataclass(frozen=True, slots=True)
class BindingProblem:
    kind: str  # structure · policy(`kit_core.E151`·`E152` 와 같은 나눔)
    tenant: str
    slot: str
    message: str


def binding_problems() -> list[BindingProblem]:
    """`kit_check` — DB `SlotBinding` 전부를 그 테넌트로 ①–⑤, 미확정 기록이 가리키는 계정 `ID`
    가 설정에 있는지. K32 가 부른다(DB 를 읽는다 — system check 는 부르지 않는다)."""
    found: list[BindingProblem] = []
    every = SlotBinding._base_manager  # check_tenancy: allow — 점검은 모든 테넌트의 행을 본다
    rows = every.select_related("tenant").order_by("tenant__slug", "slot", "key")
    single = tenancy() != "multi"
    for row in rows:
        slot = slot_named(row.slot)
        if single:
            found.append(
                BindingProblem(
                    "structure",
                    row.tenant.slug,
                    row.slot,
                    f"단일 테넌트(TENANCY=single)는 테넌트 바인딩 {row.key or '-'} → "
                    f"{row.adapter}/{row.account} 를 읽지 않는다 — kit_slots unbind 로 지우고 "
                    "설정 SLOTS 로 바꾼다",
                )
            )
            continue
        try:
            if slot is None:
                raise UnknownSlot(f"모르는 자리 {row.slot!r}")
            boundary.admit_binding(slot, row.key, row.adapter, row.account, row.tenant)
        except (SlotMisconfigured, KeyError) as error:
            policy = isinstance(error, DemoModeViolation | FakeNotAllowed | BindingNotAllowed)
            kind = "policy" if policy else "structure"
            found.append(BindingProblem(kind, row.tenant.slug, row.slot, str(error)))
    for item in pending():
        slot = slot_named(item.slot)
        if slot is None:
            continue
        if not item.adapter or not item.account_id:
            continue  # 미배정 — `kit_slots unassigned` 가 낸다
        try:
            boundary.alias_for_id(slot, item.adapter, item.account_id)
        except SlotMisconfigured as error:
            found.append(
                BindingProblem(
                    "structure",
                    item.tenant_id,
                    item.slot,
                    f"{error} — 미확정 {item.source} {item.count}건",
                )
            )
    return found
