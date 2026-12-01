"""테넌트 바인딩 저장 `bind()`·`unbind()` 와 DB 바인딩·기록 계정 검사(M0.1 「테넌트 바인딩」).

관리 명령·관리 화면·시험이 모두 이 함수 하나로 `SlotBinding` 을 바꾼다(모델 `clean` 이 아니다).
경계는 `boundary.admit_binding`(①–⑤, 생성 없이). 사람의 입력이므로 거부는 설정 오류가 아니라
`InvalidBinding`(400)·`AccountNotAllowed`(403, 보안 기록)다.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass

from django.apps import apps
from django.db import transaction

from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.ext import boundary
from sandcorp_kit.core.ext.errors import (
    AccountNotAllowed,
    BindingNotAllowed,
    InvalidBinding,
    SlotMisconfigured,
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
    """(테넌트, 자리, 키) → (어댑터, 계정 별칭). 같은 행이 있으면 바꾼다. 감사 `ACTION`."""
    target = _slot(slot)
    try:
        k = target.key_of(key or None) if target.cardinality == "keyed" else ""
        boundary.admit_binding(target, k, adapter, account, tenant)
    except BindingNotAllowed as error:
        _refused(tenant, target.name, adapter, account)
        raise AccountNotAllowed(str(error)) from error
    except (SlotMisconfigured, KeyError) as error:
        raise InvalidBinding(str(error)) from error
    with with_tenant(tenant), transaction.atomic():
        row = SlotBinding.objects.select_for_update().filter(slot=target.name, key=k).first()
        before = None if row is None else f"{row.adapter}/{row.account}"
        if row is None:
            row = SlotBinding(slot=target.name, key=k)
        row.adapter, row.account, row.updated_at = adapter, account, now()
        row.save()
        _audit(tenant, row.pk, before, f"{adapter}/{account}", via)
    return row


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


def _refused(tenant: Tenant, slot: str, adapter: str, account: str) -> None:
    if not apps.is_installed("sandcorp_kit.audit"):
        return
    from sandcorp_kit.audit.security import record_security

    record_security(
        "core.slot.denied",
        "account_not_allowed",
        meta={"slot": slot, "adapter": adapter, "account": account, "entrance": "bind"},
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


PendingSource = Callable[[], Iterable[Pending]]

# 외부 효과 기록을 가진 모듈이 등록한다(notify: Message, 결제가 생기면 Payment·Refund).
RECORDS: Registry[str, PendingSource] = Registry("core.ext.records")


def pending() -> list[Pending]:
    found: list[Pending] = []
    for source in RECORDS.values():
        found.extend(source())
    return sorted(found, key=lambda p: (p.slot, p.adapter, p.account_id, p.tenant_id, p.source))


@dataclass(frozen=True, slots=True)
class BindingProblem:
    kind: str  # binding · recorded
    tenant: str
    slot: str
    message: str


def binding_problems() -> list[BindingProblem]:
    """`kit_check` — DB `SlotBinding` 전부를 그 테넌트로 ①–⑤, 미확정 기록이 가리키는 계정 `ID`
    가 설정에 있는지. K32 가 부른다(DB 를 읽는다 — system check 는 부르지 않는다)."""
    found: list[BindingProblem] = []
    every = SlotBinding._base_manager  # check_tenancy: allow — 점검은 모든 테넌트의 행을 본다
    rows = every.select_related("tenant").order_by("tenant__slug", "slot", "key")
    for row in rows:
        slot = slot_named(row.slot)
        try:
            if slot is None:
                raise UnknownSlot(f"모르는 자리 {row.slot!r}")
            boundary.admit_binding(slot, row.key, row.adapter, row.account, row.tenant)
        except (SlotMisconfigured, KeyError) as error:
            found.append(BindingProblem("binding", row.tenant.slug, row.slot, str(error)))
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
                    "recorded",
                    item.tenant_id,
                    item.slot,
                    f"{error} — 미확정 {item.source} {item.count}건",
                )
            )
    return found
