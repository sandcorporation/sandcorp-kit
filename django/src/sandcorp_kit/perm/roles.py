"""역할 서비스 — 복제·고치기·배정·해제·멤버십 비활성·되살리기(spec/modules/perm.md 「보호 규칙」).

보호 규칙은 권한 상승 경계다. 어기면 403 `role_protected` 와 보안 기록(action=동작 스코프,
reason=규칙 이름)을 남긴다. 규칙을 보는 순서(여럿 걸리면 앞의 것):

1. `global_role` ③ 전역(`tenant=null`)·기본 역할은 고치지 못한다(복제만).
2. `self_role` ② 자기 멤버십의 배정·해제·비활성, 자기가 가진 역할 고치기 금지.
3. `owner_only` ④ owner 역할(과 owner 멤버십 비활성)은 owner 만.
4. `delegation_ceiling` ① 배정·복제·고치기의 결과 스코프가 편집자 실효 스코프의 부분집합.
5. `last_owner` ⑤ 강등·비활성 뒤 활성 owner 가 0 이면 거부. 테넌트의 owner 배정 행을 모두
   `SELECT … FOR UPDATE` 로 잠근 뒤 센다(owner 둘이 동시에 서로 강등해도 하나만 성공).

`kind` 가 `system`·`job` 인 주체(운영 명령)는 사람이 아니므로 ② 에 걸리지 않고 ④ 에서 owner 로
본다. ①·③·⑤ 는 그대로다.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from typing import Literal, cast

from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Q

from sandcorp_kit.audit.record import JSONValue, record_change
from sandcorp_kit.audit.security import deny, refuse
from sandcorp_kit.core.context import current_tenant
from sandcorp_kit.core.errors import InvalidArgs, NotFound, NotPermitted
from sandcorp_kit.core.events import JSON, emit
from sandcorp_kit.core.models import Membership, Tenant
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.core.scopes import covers_all, invalid_patterns, normalize
from sandcorp_kit.perm.check import require
from sandcorp_kit.perm.conf import KEY, MEMBER_MANAGE, OWNER, ROLE_MANAGE, ROLE_READ
from sandcorp_kit.perm.models import Role, RoleAssignment
from sandcorp_kit.perm.signals import role_changed

Rule = Literal["global_role", "self_role", "owner_only", "delegation_ceiling", "last_owner"]

_MESSAGES: dict[Rule, str] = {
    "global_role": "전역·기본 역할은 고칠 수 없다 — 복제해서 쓴다",
    "self_role": "자기 역할은 배정·해제·편집할 수 없다",
    "owner_only": "owner 역할은 owner 만 배정·해제할 수 있다",
    "delegation_ceiling": "자기 권한보다 넓은 역할은 배정·편집할 수 없다",
    "last_owner": "마지막 owner 는 강등·비활성할 수 없다",
}


class RoleProtected(NotPermitted):
    """역할 보호 규칙 위반. 보안 기록에 남는다."""

    code = "role_protected"
    status = 403
    security = True


def _protect(
    rule: Rule, action: str, *, role: Role | None = None, membership: Membership | None = None
) -> RoleProtected:
    meta: dict[str, object] = {}
    if role is not None:
        meta["role"] = role.key
    if membership is not None:
        meta["membership"] = membership.pk
    return refuse(RoleProtected(_MESSAGES[rule]), action, rule, target=role, meta=meta)


class _Violation(Exception):
    """트랜잭션 안에서 판정한 위반. `_recorded` 가 롤백 뒤에 기록한다."""

    def __init__(
        self,
        rule: Rule,
        action: str,
        *,
        role: Role | None = None,
        membership: Membership | None = None,
    ) -> None:
        super().__init__(rule)
        self.rule, self.action, self.role, self.membership = rule, action, role, membership


@contextmanager
def _recorded() -> Iterator[None]:
    """위반을 업무 트랜잭션이 롤백된 **뒤** 보안 기록으로 남긴다(같은 연결에 쓰는 SQLite 에서도)."""
    try:
        yield
    except _Violation as v:
        raise _protect(v.rule, v.action, role=v.role, membership=v.membership) from None


# 조회 ------------------------------------------------------------------------


def visible_roles(tenant: Tenant) -> list[Role]:
    """전역 역할 다음 테넌트 역할, 키 순."""
    roles = Role.objects.filter(Q(tenant__isnull=True) | Q(tenant=tenant))
    return sorted(roles, key=lambda r: (r.tenant_id is not None, r.key))


def find_role(key: str) -> Role:
    """문맥 테넌트에서 보이는 역할. 없으면 404 `not_found`."""
    for role in visible_roles_by_key(current_tenant(), key):
        return role
    raise NotFound("역할이 없다")


def visible_roles_by_key(tenant: Tenant, key: str) -> list[Role]:
    roles = Role.objects.filter(Q(tenant__isnull=True) | Q(tenant=tenant), key=key)
    return sorted(roles, key=lambda r: r.tenant_id is None)  # 테넌트 역할이 먼저


def find_membership(membership_id: int) -> Membership:
    """문맥 테넌트의 멤버십. 다른 테넌트의 것은 없는 것과 같다(404)."""
    found = Membership.objects.filter(pk=membership_id, tenant=current_tenant()).first()
    if found is None:
        raise NotFound("멤버십이 없다")
    return found


def role_keys(membership: Membership) -> list[str]:
    rows = RoleAssignment.objects.filter(membership=membership).values_list("role__key", flat=True)
    return sorted(rows)


def list_roles(principal: Principal) -> list[Role]:
    require(principal, ROLE_READ)
    return visible_roles(current_tenant())


# 판단 도우미 -----------------------------------------------------------------


def _is_machine(principal: Principal) -> bool:
    return principal.kind in ("system", "job")


def _is_self(principal: Principal, membership: Membership) -> bool:
    return principal.user_id is not None and str(membership.user_id) == principal.user_id


def _is_owner(principal: Principal) -> bool:
    if _is_machine(principal):
        return True
    if principal.membership_id is None:
        return False
    return _holds_owner(principal.membership_id)


def _holds_owner(membership_id: int, *, active_only: bool = True) -> bool:
    rows = RoleAssignment.objects.filter(
        membership_id=membership_id, role__tenant__isnull=True, role__key=OWNER
    )
    if active_only:
        rows = rows.filter(membership__status=Membership.Status.ACTIVE)
    return rows.exists()


def _holds(principal: Principal, role: Role) -> bool:
    if principal.membership_id is None:
        return False
    return RoleAssignment.objects.filter(membership_id=principal.membership_id, role=role).exists()


def _is_owner_role(role: Role) -> bool:
    return role.tenant_id is None and role.key == OWNER


def _check_grant(
    principal: Principal,
    role: Role,
    *,
    membership: Membership | None = None,
    ceiling: bool = True,
) -> None:
    """역할을 주고 거두는 규칙 ④·① — 배정·해제·초대가 함께 쓴다(`_recorded` 안에서 부른다).

    owner 역할은 owner 만(④). `ceiling` 이면 역할 스코프가 주체 스코프로 덮여야 한다(①) —
    거두는 쪽(해제·초대 취소)에는 상한이 없다.
    """
    if _is_owner_role(role) and not _is_owner(principal):
        raise _Violation("owner_only", MEMBER_MANAGE, role=role, membership=membership)
    if ceiling and not covers_all(principal.scopes, role.scopes):
        raise _Violation("delegation_ceiling", MEMBER_MANAGE, role=role, membership=membership)


def _lock_owner_assignments(tenant: Tenant) -> list[RoleAssignment]:
    """테넌트의 owner 배정 행 전체를 pk 순으로 잠근다(JOIN 없이 — 잠금이 다른 표로 번지지 않게)."""
    members = Membership.objects.filter(tenant=tenant).values("pk")
    owner = Role.objects.filter(tenant__isnull=True, key=OWNER).values("pk")
    rows = RoleAssignment.objects.select_for_update().filter(
        role_id__in=owner, membership_id__in=members
    )
    return list(rows.order_by("pk"))


def _guard_last_owner(action: str, membership: Membership, role: Role) -> None:
    """`membership` 의 owner 몫이 빠진 뒤 남는 활성 owner 가 없으면 거부(트랜잭션 안에서)."""
    rows = _lock_owner_assignments(membership.tenant)
    others = sorted({r.membership_id for r in rows} - {membership.pk})
    locked = Membership.objects.select_for_update().filter(pk__in=others).order_by("pk")
    statuses = list(locked.values_list("status", flat=True))
    if Membership.Status.ACTIVE not in statuses:
        raise _Violation("last_owner", action, role=role, membership=membership)


def _user_pk(principal: Principal) -> int | str | None:
    if principal.user_id is None:
        return None
    return cast(int | str, get_user_model()._meta.pk.to_python(principal.user_id))


def _jv(keys: Sequence[str]) -> list[JSONValue]:
    return [*keys]


def _changed(tenant: Tenant, change: str, role: Role, membership: Membership | None = None) -> None:
    fields: dict[str, JSON] = {
        "tenant_id": tenant.pk,
        "change": change,
        "role": role.key,
        "membership_id": None if membership is None else membership.pk,
    }
    emit(
        "perm.role.changed",
        payload=fields,
        aggregate=role,
        tenant=tenant,
        signal=role_changed,
        sender=Role,
        signal_kwargs=fields,
    )


# 배정 ------------------------------------------------------------------------


def assign_role(principal: Principal, membership_id: int, key: str) -> list[str]:
    """멤버십에 역할을 더한다. 이미 있으면 그대로. 결과 역할 키 목록."""
    require(principal, MEMBER_MANAGE)
    with _recorded(), transaction.atomic():
        membership, role = find_membership(membership_id), find_role(key)
        if _is_self(principal, membership):
            raise _Violation("self_role", MEMBER_MANAGE, role=role, membership=membership)
        _check_grant(principal, role, membership=membership)
        before = role_keys(membership)
        _, created = RoleAssignment.objects.get_or_create(
            membership=membership, role=role, defaults={"granted_by_id": _user_pk(principal)}
        )
        after = role_keys(membership)
        if created:
            record_change(
                "perm.role.assigned",
                target_type="membership",
                target_id=membership.pk,
                changes={"roles": [_jv(before), _jv(after)]},
                meta={"role": role.key},
            )
            _changed(membership.tenant, "assigned", role, membership)
        return after


def authorize_client_role(
    principal: Principal, tenant: Tenant, role: Role, *, assign: bool = True
) -> None:
    """멤버십 없는 배정 대상(서비스 클라이언트)의 배정·해제 지킴 — `assign_role` 과 같은 규칙.

    `member.manage` 가 있고 주체의 테넌트가 `tenant` 일 것, owner 역할은 owner 만, 배정은 역할
    스코프가 주체 스코프의 부분집합일 것(해제에는 상한이 없다). `system`·`job` 주체는 owner 로 본다.
    거부는 보안 기록과 함께 403.
    """
    if _is_machine(principal):
        return
    if principal.tenant_id != tenant.pk:
        raise deny(MEMBER_MANAGE, reason="tenant")
    require(principal, MEMBER_MANAGE)
    with _recorded(), transaction.atomic():
        _check_grant(principal, role, ceiling=assign)


def unassign_role(principal: Principal, membership_id: int, key: str) -> list[str]:
    """멤버십에서 역할을 뺀다. 없으면 그대로. 결과 역할 키 목록."""
    require(principal, MEMBER_MANAGE)
    with _recorded(), transaction.atomic():
        membership, role = find_membership(membership_id), find_role(key)
        if _is_self(principal, membership):
            raise _Violation("self_role", MEMBER_MANAGE, role=role, membership=membership)
        _check_grant(principal, role, membership=membership, ceiling=False)
        if _is_owner_role(role):
            _guard_last_owner(MEMBER_MANAGE, membership, role)
        before = role_keys(membership)
        deleted, _ = RoleAssignment.objects.filter(membership=membership, role=role).delete()
        after = role_keys(membership)
        if deleted:
            record_change(
                "perm.role.unassigned",
                target_type="membership",
                target_id=membership.pk,
                changes={"roles": [_jv(before), _jv(after)]},
                meta={"role": role.key},
            )
            _changed(membership.tenant, "unassigned", role, membership)
        return after


def disable_membership(principal: Principal, membership_id: int) -> Membership:
    """멤버십을 `disabled` 로. owner 멤버십이면 ④·⑤ 가 걸린다. 이미 `disabled` 면 그대로."""
    return _set_membership_status(principal, membership_id, Membership.Status.DISABLED)


def enable_membership(principal: Principal, membership_id: int) -> Membership:
    """`disabled` 멤버십을 `active` 로 되살린다. 다음 요청부터 테넌트 문지기를 지난다.

    `disable_membership` 과 같은 입구 — `member.manage`, ② 자기 자신, ④ owner 멤버십은 owner 만
    (⑤ 는 활성 owner 가 늘기만 하므로 걸리지 않는다). `disabled` 가 아니면(이미 활성이거나 초대
    중이면) 그대로 돌려주고 감사 행을 남기지 않는다.
    """
    return _set_membership_status(principal, membership_id, Membership.Status.ACTIVE)


def _set_membership_status(
    principal: Principal, membership_id: int, target: Membership.Status
) -> Membership:
    """`disable_membership`·`enable_membership` 의 한 입구. 권한·보호 규칙·감사 행이 여기 한 곳."""
    disabling = target == Membership.Status.DISABLED
    require(principal, MEMBER_MANAGE)
    with _recorded(), transaction.atomic():
        membership = find_membership(membership_id)
        owner = Role.objects.filter(tenant__isnull=True, key=OWNER).first()
        if _is_self(principal, membership):
            raise _Violation("self_role", MEMBER_MANAGE, role=owner, membership=membership)
        # 비활성 owner 도 owner 몫이다 — 되살리는 쪽은 상태와 무관하게 owner 배정을 본다.
        if owner is not None and _holds_owner(membership.pk, active_only=disabling):
            if not _is_owner(principal):
                raise _Violation("owner_only", MEMBER_MANAGE, role=owner, membership=membership)
            if disabling:
                _guard_last_owner(MEMBER_MANAGE, membership, owner)
        before = membership.status
        if (before == Membership.Status.DISABLED) == disabling:
            return membership  # 끄는데 이미 꺼졌거나, 켜는데 꺼진 것이 아니다 — 그대로
        membership.status = target
        membership.save(update_fields=["status"])
        record_change(
            "perm.membership.disabled" if disabling else "perm.membership.enabled",
            target_type="membership",
            target_id=membership.pk,
            changes={"status": [before, membership.status]},
        )
        return membership


# 역할 편집 -------------------------------------------------------------------


def _clean_scopes(scopes: Sequence[object]) -> frozenset[str]:
    if not all(isinstance(s, str) for s in scopes):
        raise InvalidArgs("스코프는 문자열 배열이다", fields={"scopes": ["invalid_scope"]})
    values = [str(s) for s in scopes]
    if invalid_patterns(values):
        raise InvalidArgs("틀린 스코프가 있다", fields={"scopes": ["invalid_scope"]})
    return normalize(values)


def _clean_name(name: object) -> str:
    if not isinstance(name, str) or not name.strip() or len(name) > 200:
        raise InvalidArgs("이름은 1–200자", fields={"name": ["invalid"]})
    return name.strip()


def clone_role(principal: Principal, source_key: str, key: str, name: object) -> Role:
    """보이는 역할을 테넌트 역할로 복제한다. 새 키는 전역·테넌트 역할과 겹칠 수 없다."""
    require(principal, ROLE_MANAGE)
    if not KEY.fullmatch(key):
        raise InvalidArgs("역할 키가 틀렸다", fields={"key": ["invalid"]})
    clean_name = _clean_name(name)
    with _recorded(), transaction.atomic():
        tenant = current_tenant()
        source = find_role(source_key)
        if visible_roles_by_key(tenant, key):
            raise InvalidArgs("이미 있는 역할 키다", fields={"key": ["taken"]})
        if not covers_all(principal.scopes, source.scopes):
            raise _Violation("delegation_ceiling", ROLE_MANAGE, role=source)
        role = Role.objects.create(
            tenant=tenant, key=key, name=clean_name, scopes=sorted(source.scopes), system=False
        )
        record_change(
            "perm.role.created",
            target_type="role",
            target_id=role.pk,
            changes={"key": [None, key], "scopes": [None, _jv(role.scopes)]},
            meta={"from": source.key},
        )
        _changed(tenant, "created", role)
        return role


def update_role(
    principal: Principal, key: str, *, scopes: Sequence[object] | None, name: object = None
) -> Role:
    """테넌트 역할의 스코프·이름을 고친다."""
    require(principal, ROLE_MANAGE)
    wanted = None if scopes is None else _clean_scopes(scopes)
    clean_name = None if name is None else _clean_name(name)
    with _recorded(), transaction.atomic():
        role = find_role(key)
        if role.is_global or role.system:
            raise _Violation("global_role", ROLE_MANAGE, role=role)
        if _holds(principal, role):
            raise _Violation("self_role", ROLE_MANAGE, role=role)
        if wanted is not None and not covers_all(principal.scopes, wanted):
            raise _Violation("delegation_ceiling", ROLE_MANAGE, role=role)
        changes: dict[str, tuple[JSONValue, JSONValue]] = {}
        if wanted is not None and sorted(wanted) != list(role.scopes):
            changes["scopes"] = (_jv(role.scopes), _jv(sorted(wanted)))
            role.scopes = sorted(wanted)
        if clean_name is not None and clean_name != role.name:
            changes["name"] = (role.name, clean_name)
            role.name = clean_name
        if changes:
            role.save(update_fields=["scopes", "name"])
            record_change(
                "perm.role.updated", target_type="role", target_id=role.pk, changes=changes
            )
            _changed(current_tenant(), "updated", role)
        return role
