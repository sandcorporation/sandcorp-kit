"""초대 링크 — 만들기·취소·살펴보기·받기(spec/modules/perm.md 「초대 링크」).

링크 주소와 화면은 앱 몫이고 키트는 토큰만 돌려준다. 토큰은 만든 직후 한 번만 돌려주고 해시만
저장하며, 감사 기록·로그·오류에는 토큰도 해시도 남기지 않는다.

역할은 받을 때 붙지만 규칙은 `assign_role` 과 같은 함수(`roles._check_grant`)를 만들 때와 받을 때
두 번 지난다 — 만든 뒤 권한을 잃은 사람의 링크는 취소된 것과 같다.

받기의 잠금 차례는 초대 → 사용자 → 멤버십이다. 사용자 행을 잠그므로 한 사람이 서로 다른 초대를
겹쳐 받아도 앱의 거절(`PERM["INVITE_CHECK"]`)이 앞의 결과를 본다.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from django.contrib.auth import get_user_model
from django.contrib.auth.base_user import AbstractBaseUser
from django.db import connection, transaction
from django.views.decorators.debug import sensitive_variables

from sandcorp_kit.audit.record import record_change
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import current_tenant, with_tenant
from sandcorp_kit.core.errors import Conflict, NotFound, NotPermitted, TenantForbidden
from sandcorp_kit.core.ids import token_urlsafe
from sandcorp_kit.core.models import Membership, Tenant
from sandcorp_kit.core.principal import SESSION_ISSUER, Principal
from sandcorp_kit.perm import roles
from sandcorp_kit.perm.check import ALLOWED, check, require
from sandcorp_kit.perm.conf import MEMBER_MANAGE, OWNER, invite_check, invite_days
from sandcorp_kit.perm.effective import membership_scopes
from sandcorp_kit.perm.models import Invite, Role, RoleAssignment

_TOKEN_BYTES = 32
_MAX_TOKEN = 200

_REASONS = {
    "expired": "기한이 지난 초대다",
    "canceled": "취소된 초대다",
    "used": "이미 쓴 초대다",
    "removed": "내보내기 전에 만든 초대로는 다시 들어올 수 없다",
}


class InviteUnusable(Conflict):
    """있는 초대지만 쓸 수 없다. `reason` ∈ expired·canceled·used·removed. 없는 것은 404."""

    code = "invite_unusable"
    status = 409


def _unusable(reason: str) -> InviteUnusable:
    return InviteUnusable(_REASONS[reason], extra={"reason": reason})


@dataclass(frozen=True, slots=True)
class CreatedInvite:
    invite: Invite
    # 다시 얻을 길이 없다. `repr` 에 넣지 않는다(로그에 남지 않게).
    token: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class InvitePreview:
    tenant: Tenant
    invited_by: AbstractBaseUser | None
    role: Role
    expires_at: datetime


@dataclass(frozen=True, slots=True)
class AcceptedInvite:
    tenant: Tenant
    membership: Membership
    # 거짓이면 이미 `active` 구성원이라 아무것도 바꾸지 않았다(초대도 남는다).
    joined: bool


def _hash(token: str) -> str:
    # 토큰이 32바이트 난수라 늘려 뽑기(KDF)·서버 비밀이 필요 없다.
    return hashlib.sha256(token.encode("ascii")).hexdigest()


@sensitive_variables("token")
def _find(token: object) -> Invite:
    """토큰의 초대 한 줄(테넌트 문맥 밖). 없으면 404 `not_found`."""
    found = None
    if isinstance(token, str) and token.isascii() and 0 < len(token) <= _MAX_TOKEN:
        rows = Invite.unscoped(reason="초대 토큰으로 그 초대의 테넌트를 찾는다")
        found = rows.select_related("tenant").filter(token_hash=_hash(token)).first()
    if found is None:
        raise NotFound("초대가 없다")
    if found.tenant.status != Tenant.Status.ACTIVE:
        raise TenantForbidden("테넌트를 쓸 수 없다")
    return found


def _inviter_still_grants(invite: Invite) -> bool:
    """초대한 사람이 지금도 그 역할로 초대할 수 있는가. 멤버십 없이 만든 초대는 참."""
    if invite.inviter_id is None:
        return True
    membership = roles.find_membership(invite.inviter_id)
    # 초대를 만든 뒤 내보낸 적이 있으면, 되살렸어도 옛 링크는 살아나지 않는다.
    if membership.disabled_at is not None and membership.disabled_at >= invite.created_at:
        return False
    inviter = Principal(
        iss=SESSION_ISSUER,
        sub=str(membership.user_id),
        kind="user",
        via="web",
        user_id=str(membership.user_id),
        tenant_id=invite.tenant_id,
        membership_id=membership.pk,
        scopes=membership_scopes(membership.pk),
    )
    if check(inviter, MEMBER_MANAGE) is not ALLOWED:
        return False
    try:
        roles._check_grant(inviter, invite.role)
    except roles._Violation:
        return False
    return True


def _require_usable(invite: Invite) -> None:
    if invite.used_at is not None:
        raise _unusable("used")
    if invite.canceled_at is not None:
        raise _unusable("canceled")
    if invite.expires_at <= now():
        raise _unusable("expired")
    if not _inviter_still_grants(invite):
        raise _unusable("canceled")


@sensitive_variables("token")
def create_invite(principal: Principal, role_key: str) -> CreatedInvite:
    """문맥 테넌트의 초대 링크를 만든다. 역할 규칙은 `assign_role` 과 같다(④·①)."""
    require(principal, MEMBER_MANAGE)
    with roles._recorded(), transaction.atomic():
        role = roles.find_role(role_key)
        roles._check_grant(principal, role)
        token = token_urlsafe(_TOKEN_BYTES)
        created = now()
        invite = Invite.objects.create(
            tenant=current_tenant(),
            token_hash=_hash(token),
            role=role,
            created_by_id=roles._user_pk(principal),
            inviter_id=None if roles._is_machine(principal) else principal.membership_id,
            by_owner=roles._is_owner(principal),
            created_at=created,
            expires_at=created + timedelta(days=invite_days()),
        )
        record_change(
            "perm.invite.created",
            target_type="invite",
            target_id=invite.pk,
            changes={
                "role": [None, role.key],
                "expires_at": [None, invite.expires_at.isoformat()],
            },
        )
        return CreatedInvite(invite, token)


def cancel_invite(principal: Principal, invite_id: int) -> Invite:
    """초대를 거둔다. owner 초대는 owner 만. 이미 취소했으면 그대로, 이미 썼으면 409.

    다른 테넌트의 초대는 없는 것과 같다(404).
    """
    require(principal, MEMBER_MANAGE)
    with roles._recorded(), transaction.atomic():
        invite = Invite.objects.select_for_update().filter(pk=invite_id).first()
        if invite is None:
            raise NotFound("초대가 없다")
        roles._check_grant(principal, invite.role, ceiling=False)
        if invite.used_at is not None:
            raise _unusable("used")
        if invite.canceled_at is not None:
            return invite
        invite.canceled_at = now()
        invite.save(update_fields=["canceled_at"])
        record_change(
            "perm.invite.canceled",
            target_type="invite",
            target_id=invite.pk,
            changes={"canceled_at": [None, invite.canceled_at.isoformat()]},
        )
        return invite


@sensitive_variables("token")
def peek_invite(token: str) -> InvitePreview:
    """받기 전에 보는 테넌트·초대한 사람. 쓸 수 없으면 404 `not_found` 나 409 `invite_unusable`."""
    invite = _find(token)
    with with_tenant(invite.tenant):
        _require_usable(invite)
        return InvitePreview(invite.tenant, invite.created_by, invite.role, invite.expires_at)


def lock_user(user_id: int | str) -> AbstractBaseUser:
    """사용자 행을 잠근다(트랜잭션 안에서). 받기가 `INVITE_CHECK` 전에 잠그는 그 잠금이다.

    앱이 같은 정책(예: 한 사람은 테넌트 하나)을 지키는 다른 길(테넌트 만들기)에서도 부른다.
    """
    # NO KEY: 이 사용자를 가리키는 행을 넣는 다른 트랜잭션(FK 검사)은 막지 않는다.
    rows = get_user_model()._default_manager.select_for_update(
        no_key=connection.features.has_select_for_no_key_update
    )
    return rows.get(pk=user_id)


def _session_user(principal: Principal) -> int | str:
    """초대를 받는 것은 로그인한 사람의 웹 세션뿐 — 토큰 위임·기계 주체는 테넌트에 들지 못한다."""
    user_id = roles._user_pk(principal)
    if principal.iss != SESSION_ISSUER or user_id is None:
        raise NotPermitted("초대는 로그인한 사람의 웹 세션에서만 받는다")
    return user_id


@sensitive_variables("token")
def accept_invite(principal: Principal, token: str) -> AcceptedInvite:
    """초대를 받아 멤버십을 `active` 로 만들고 초대의 역할만 붙인다.

    `active` 가 아니던 멤버십에 남은 배정은 지운다. 이미 `active` 면 아무것도 바꾸지 않고
    `joined=False`. 앱의 거절(`PERM["INVITE_CHECK"]`)이 오류를 올리면 모두 롤백된다.
    """
    user_id = _session_user(principal)
    found = _find(token)
    tenant = found.tenant
    with with_tenant(tenant), roles._recorded(), transaction.atomic():
        invite = _lock_invite(found.pk)
        user = lock_user(user_id)
        membership = (
            Membership.objects.select_for_update().filter(tenant=tenant, user_id=user.pk).first()
        )
        if membership is not None and membership.status == Membership.Status.ACTIVE:
            return AcceptedInvite(tenant, membership, joined=False)
        _require_usable(invite)
        if membership is not None:
            _require_may_return(invite, membership)
        _run_app_check(invite, user)
        return AcceptedInvite(tenant, _join(invite, user, membership), joined=True)


def _lock_invite(invite_id: int) -> Invite:
    invite = Invite.objects.select_for_update().filter(pk=invite_id).first()
    if invite is None:
        raise NotFound("초대가 없다")
    return invite


def _require_may_return(invite: Invite, membership: Membership) -> None:
    """`active` 가 아닌 멤버십이 이 초대로 돌아올 수 있는가."""
    if membership.disabled_at is not None and membership.disabled_at >= invite.created_at:
        raise _unusable("removed")
    if not roles._holds_owner(membership.pk, active_only=False):
        return
    # ④ owner 멤버십의 되살리기는 owner 만 — 초대한 쪽이 owner 여야 한다.
    inviter_is_owner = (
        invite.by_owner if invite.inviter_id is None else roles._holds_owner(invite.inviter_id)
    )
    if not inviter_is_owner:
        owner = Role.objects.get(tenant__isnull=True, key=OWNER)
        raise roles._Violation("owner_only", MEMBER_MANAGE, role=owner, membership=membership)


def _run_app_check(invite: Invite, user: AbstractBaseUser) -> None:
    if (refuse := invite_check()) is not None:
        refuse(invite, user)


def _join(invite: Invite, user: AbstractBaseUser, membership: Membership | None) -> Membership:
    tenant, role = invite.tenant, invite.role
    status = None if membership is None else membership.status
    if membership is None:
        membership = Membership.objects.create(
            tenant=tenant, user_id=user.pk, status=Membership.Status.ACTIVE
        )
        before: list[str] = []
        dropped: list[Role] = []
    else:
        before = roles.role_keys(membership)
        left = RoleAssignment.objects.filter(membership=membership)
        dropped = [a.role for a in left.select_related("role") if a.role_id != role.pk]
        left.delete()  # 전에 가졌던 역할이 함께 살아나지 않게
        membership.status = Membership.Status.ACTIVE
        membership.save(update_fields=["status"])
    RoleAssignment.objects.create(
        membership=membership, role=role, granted_by_id=invite.created_by_id
    )
    invite.used_at = now()
    invite.used_by_id = user.pk
    invite.save(update_fields=["used_at", "used_by"])
    record_change(
        "perm.invite.accepted",
        target_type="invite",
        target_id=invite.pk,
        changes={"used_at": [None, invite.used_at.isoformat()]},
        meta={"membership": membership.pk, "role": role.key},
    )
    record_change(
        "perm.role.assigned",
        target_type="membership",
        target_id=membership.pk,
        changes={
            "status": [status, membership.status],
            "roles": [roles._jv(before), roles._jv([role.key])],
        },
        meta={"role": role.key, "invite": invite.pk},
    )
    for old in dropped:
        roles._changed(tenant, "unassigned", old, membership)
    roles._changed(tenant, "assigned", role, membership)
    return membership
