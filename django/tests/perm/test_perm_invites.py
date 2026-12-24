"""초대 링크 — 만들기·취소·살펴보기·받기(spec/modules/perm.md 「초대 링크」)."""

import hashlib
import json
from collections.abc import Iterator
from datetime import timedelta
from typing import cast

import pytest
from django.conf import settings
from django.contrib.auth.models import User
from django.core.exceptions import ImproperlyConfigured
from django.forms.models import model_to_dict
from django.test import override_settings

from sandcorp_kit.audit.context import audit_context
from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import (
    Conflict,
    InsufficientScope,
    NotFound,
    NotPermitted,
    TenantForbidden,
)
from sandcorp_kit.core.models import Membership, Tenant
from sandcorp_kit.core.ops import system_principal
from sandcorp_kit.core.principal import SESSION_ISSUER, Principal
from sandcorp_kit.perm import invites, roles
from sandcorp_kit.perm.conf import invite_check, invite_days
from sandcorp_kit.perm.effective import membership_scopes
from sandcorp_kit.perm.models import Invite, Role, RoleAssignment
from sandcorp_kit.perm.signals import role_changed
from tests.people import member


def _who(m: Membership) -> Principal:
    return Principal(
        iss=SESSION_ISSUER,
        sub=str(m.user_id),
        kind="user",
        via="web",
        user_id=str(m.user_id),
        tenant_id=m.tenant_id,
        membership_id=m.pk,
        scopes=membership_scopes(m.pk),
    )


def _outsider(user: User) -> Principal:
    """테넌트 문맥 밖의 로그인한 사람 — 받는 쪽."""
    return Principal(
        iss=SESSION_ISSUER, sub=str(user.pk), kind="user", via="web", user_id=str(user.pk)
    )


def _perm(**extra: object) -> dict[str, object]:
    declared = cast(dict[str, object], settings.SANDCORP_KIT["PERM"])
    perm = {**declared, "INVITE_CHECK": None, **extra}
    return {**settings.SANDCORP_KIT, "PERM": perm}


@pytest.fixture(autouse=True)
def _no_app_check() -> Iterator[None]:
    with override_settings(SANDCORP_KIT=_perm()):
        yield


@pytest.fixture
def clock() -> Iterator[FixedClock]:
    with use_clock(FixedClock()) as fixed:
        assert isinstance(fixed, FixedClock)
        yield fixed


@pytest.fixture
def hanbit(db: None, clock: FixedClock) -> Tenant:
    return Tenant.objects.create(slug="hanbit", name="한빛 수학학원")


def _invite(by: Membership, role: str = "staff") -> invites.CreatedInvite:
    with with_tenant(by.tenant):
        return invites.create_invite(_who(by), role)


def _cancel(by: Membership, invite_id: int) -> Invite:
    with with_tenant(by.tenant):
        return invites.cancel_invite(_who(by), invite_id)


def _disable(by: Membership, target: Membership) -> None:
    with with_tenant(by.tenant):
        roles.disable_membership(_who(by), target.pk)


def _accept(user: User, token: str) -> invites.AcceptedInvite:
    return invites.accept_invite(_outsider(user), token)


def _row(invite: Invite) -> Invite:
    with with_tenant(invite.tenant):
        return Invite.objects.get(pk=invite.pk)


def _keys(m: Membership) -> list[str]:
    return roles.role_keys(m)


def _refused(call: object, *args: object) -> str:
    with pytest.raises(invites.InviteUnusable) as caught:
        call(*args)  # type: ignore[operator]
    return caught.value.extra["reason"]


# 설정 -------------------------------------------------------------------------


@pytest.mark.parametrize("days", [0, -1, "7", 1.5, True])
def test_bad_invite_days_is_a_config_error(days: object) -> None:
    with (
        override_settings(SANDCORP_KIT=_perm(INVITE_DAYS=days)),
        pytest.raises(ImproperlyConfigured),
    ):
        invite_days()


@pytest.mark.parametrize("path", ["tests.perm.없다", "tests.perm.test_perm_invites.__doc__"])
def test_bad_invite_check_is_a_config_error(path: str) -> None:
    with (
        override_settings(SANDCORP_KIT=_perm(INVITE_CHECK=path)),
        pytest.raises(ImproperlyConfigured),
    ):
        invite_check()


# 만들기 -----------------------------------------------------------------------


def test_token_is_returned_once_and_only_its_hash_is_stored(
    hanbit: Tenant, clock: FixedClock
) -> None:
    boss = member(hanbit, "boss", "owner")
    with audit_context(_who(boss), request_id="req-invite"):
        created = _invite(boss)
        joined = _accept(User.objects.create(username="kim"), created.token)
    digest = hashlib.sha256(created.token.encode()).hexdigest()
    assert len(created.token) >= 43 and created.token not in repr(created)
    assert created.invite.token_hash == digest
    assert created.invite.expires_at == clock.at + timedelta(days=7)
    assert joined.joined
    rows = AuditEvent.objects.filter(request_id="req-invite")
    assert {"perm.invite.created", "perm.invite.accepted"} <= {r.action for r in rows}
    written = json.dumps([model_to_dict(r) for r in rows], default=str)
    assert created.token not in written and digest not in written


def test_expiry_follows_the_setting(hanbit: Tenant, clock: FixedClock) -> None:
    boss = member(hanbit, "boss", "owner")
    with override_settings(SANDCORP_KIT=_perm(INVITE_DAYS=2)):
        created = _invite(boss)
    assert created.invite.expires_at == clock.at + timedelta(days=2)


def test_create_and_cancel_need_member_manage(hanbit: Tenant) -> None:
    boss, teacher = member(hanbit, "boss", "owner"), member(hanbit, "teacher", "staff")
    created = _invite(boss, "viewer")
    with pytest.raises(InsufficientScope):
        _invite(teacher, "viewer")
    with pytest.raises(InsufficientScope):
        _cancel(teacher, created.invite.pk)
    assert _row(created.invite).canceled_at is None


@pytest.mark.parametrize(
    ("role", "rule"), [("owner", "owner_only"), ("wide", "delegation_ceiling")]
)
def test_cannot_invite_with_a_role_one_cannot_assign(hanbit: Tenant, role: str, rule: str) -> None:
    director = member(hanbit, "director", "admin")
    Role.objects.create(tenant=hanbit, key="wide", name="전부", scopes=["*"])
    with audit_context(_who(director), request_id="req-wide"), pytest.raises(roles.RoleProtected):
        _invite(director, role)
    denied = AuditEvent.objects.get(request_id="req-wide", kind="security")
    assert (denied.action, denied.meta["reason"]) == ("member.manage", rule)
    with with_tenant(hanbit):
        assert not Invite.objects.exists()


def test_machine_principal_is_owner_but_still_capped_by_its_scopes(hanbit: Tenant) -> None:
    cli = system_principal("invite-command", "cli")
    narrow = Principal(
        iss=cli.iss, sub=cli.sub, kind="system", via="cli", scopes=frozenset({"member.manage"})
    )
    full = Principal(iss=cli.iss, sub=cli.sub, kind="system", via="cli", scopes=frozenset({"*"}))
    with with_tenant(hanbit):
        with pytest.raises(roles.RoleProtected):
            invites.create_invite(narrow, "staff")
        created = invites.create_invite(full, "owner")
    assert (created.invite.inviter_id, created.invite.created_by_id) == (None, None)
    accepted = _accept(User.objects.create(username="first"), created.token)
    assert _keys(accepted.membership) == ["owner"]


# 취소 -------------------------------------------------------------------------


def test_cancel_is_idempotent_and_audited_once(hanbit: Tenant) -> None:
    boss = member(hanbit, "boss", "owner")
    created = _invite(boss)
    with audit_context(_who(boss), request_id="req-cancel"):
        first = _cancel(boss, created.invite.pk)
        again = _cancel(boss, created.invite.pk)
    assert first.canceled_at == again.canceled_at is not None
    actions = [r.action for r in AuditEvent.objects.filter(request_id="req-cancel")]
    assert actions == ["perm.invite.canceled"]
    user = User.objects.create(username="kim")
    assert _refused(_accept, user, created.token) == "canceled"
    assert _refused(invites.peek_invite, created.token) == "canceled"


def test_other_tenants_invite_is_not_found(hanbit: Tenant) -> None:
    created = _invite(member(hanbit, "boss", "owner"))
    other = member(Tenant.objects.create(slug="other", name="다른 학원"), "rival", "owner")
    with pytest.raises(NotFound):
        _cancel(other, created.invite.pk)
    assert _row(created.invite).canceled_at is None


def test_only_an_owner_cancels_an_owner_invite(hanbit: Tenant) -> None:
    boss, director = member(hanbit, "boss", "owner"), member(hanbit, "director", "admin")
    created = _invite(boss, "owner")
    with pytest.raises(roles.RoleProtected):
        _cancel(director, created.invite.pk)
    assert _row(created.invite).canceled_at is None


def test_used_invite_cannot_be_canceled(hanbit: Tenant) -> None:
    boss = member(hanbit, "boss", "owner")
    created = _invite(boss)
    _accept(User.objects.create(username="kim"), created.token)
    assert _refused(_cancel, boss, created.invite.pk) == "used"


# 살펴보기 ---------------------------------------------------------------------


def test_peek_shows_tenant_inviter_and_role_without_using(hanbit: Tenant) -> None:
    boss = member(hanbit, "boss", "owner")
    created = _invite(boss)
    preview = invites.peek_invite(created.token)
    assert (preview.tenant.name, preview.role.key) == ("한빛 수학학원", "staff")
    assert preview.invited_by is not None and preview.invited_by.pk == boss.user_id
    assert _row(created.invite).used_at is None


@pytest.mark.parametrize("token", ["", "no-such-token", "초대", "x" * 201, None, 7])
def test_unknown_token_is_not_found(db: None, token: object) -> None:
    with pytest.raises(NotFound):
        invites.peek_invite(token)  # type: ignore[arg-type]


def test_expired_at_the_deadline(hanbit: Tenant, clock: FixedClock) -> None:
    boss = member(hanbit, "boss", "owner")
    created = _invite(boss)
    clock.advance(timedelta(days=7).total_seconds() - 1)
    invites.peek_invite(created.token)
    clock.advance(1)
    assert _refused(invites.peek_invite, created.token) == "expired"
    assert _refused(_accept, User.objects.create(username="kim"), created.token) == "expired"


def test_suspended_tenant_refuses(hanbit: Tenant) -> None:
    created = _invite(member(hanbit, "boss", "owner"))
    Tenant.objects.filter(pk=hanbit.pk).update(status=Tenant.Status.SUSPENDED)
    with pytest.raises(TenantForbidden):
        _accept(User.objects.create(username="kim"), created.token)


# 받기 -------------------------------------------------------------------------


def test_accept_makes_an_active_member_with_the_invited_role_once(
    hanbit: Tenant, clock: FixedClock
) -> None:
    boss = member(hanbit, "boss", "owner")
    created = _invite(boss)
    kim, lee = User.objects.create(username="kim"), User.objects.create(username="lee")
    seen: list[dict[str, object]] = []

    def listen(**kwargs: object) -> None:
        seen.append(kwargs)

    role_changed.connect(listen)
    try:
        accepted = _accept(kim, created.token)
    finally:
        role_changed.disconnect(listen)
    assert accepted.joined and accepted.tenant.pk == hanbit.pk
    assert accepted.membership.status == "active"
    assert _keys(accepted.membership) == ["staff"]
    assert RoleAssignment.objects.get(membership=accepted.membership).granted_by_id == boss.user_id
    row = _row(created.invite)
    assert (row.used_at, row.used_by_id) == (clock.at, kim.pk)
    assert [(s["change"], s["role"]) for s in seen] == [("assigned", "staff")]
    assert _refused(_accept, lee, created.token) == "used"
    assert not Membership.objects.filter(user=lee).exists()


def test_active_member_keeps_roles_and_the_invite_stays_unused(hanbit: Tenant) -> None:
    boss, kim = member(hanbit, "boss", "owner"), member(hanbit, "kim", "viewer")
    created = _invite(boss)
    accepted = _accept(kim.user, created.token)
    assert (accepted.joined, accepted.membership.pk) == (False, kim.pk)
    assert _keys(kim) == ["viewer"]
    assert _row(created.invite).used_at is None


def test_removed_member_returns_only_with_a_newer_invite(hanbit: Tenant, clock: FixedClock) -> None:
    boss, kim = member(hanbit, "boss", "owner"), member(hanbit, "kim", "admin", "viewer")
    used_by_other = _invite(boss)
    _accept(User.objects.create(username="lee"), used_by_other.token)
    older = _invite(boss)
    clock.advance(60)
    _disable(boss, kim)
    assert _refused(_accept, kim.user, older.token) == "removed"
    assert _refused(_accept, kim.user, used_by_other.token) == "used"
    assert _row(older.invite).used_at is None
    clock.advance(60)
    accepted = _accept(kim.user, _invite(boss).token)
    assert (accepted.joined, accepted.membership.pk, accepted.membership.status) == (
        True,
        kim.pk,
        "active",
    )
    assert _keys(kim) == ["staff"]  # admin·viewer 는 되살아나지 않는다


def test_returning_owner_needs_an_owner_invite(hanbit: Tenant, clock: FixedClock) -> None:
    boss, director = member(hanbit, "boss", "owner"), member(hanbit, "director", "admin")
    former = member(hanbit, "former", "owner")
    _disable(boss, former)
    clock.advance(60)
    by_director = _invite(director)
    with pytest.raises(roles.RoleProtected):
        _accept(former.user, by_director.token)
    former.refresh_from_db()
    assert (former.status, _keys(former)) == ("disabled", ["owner"])
    _accept(former.user, _invite(boss).token)
    assert _keys(former) == ["staff"]


def _demote(by: Membership, target: Membership) -> None:
    with with_tenant(by.tenant):
        roles.unassign_role(_who(by), target.pk, "admin")


def _remove_and_restore(by: Membership, target: Membership) -> None:
    _disable(by, target)
    with with_tenant(by.tenant):
        roles.enable_membership(_who(by), target.pk)


@pytest.mark.parametrize("lose", [_demote, _disable, _remove_and_restore])
def test_invite_dies_when_the_inviter_loses_the_authority(
    hanbit: Tenant, clock: FixedClock, lose: object
) -> None:
    boss, director = member(hanbit, "boss", "owner"), member(hanbit, "director", "admin")
    created = _invite(director)
    clock.advance(60)
    lose(boss, director)  # type: ignore[operator]
    assert _refused(invites.peek_invite, created.token) == "canceled"
    assert _refused(_accept, User.objects.create(username="kim"), created.token) == "canceled"


def refuse_everyone(invite: Invite, user: User) -> None:
    """앱 정책 — 초대와 받는 사람을 넘겨받는다."""
    raise Conflict(f"{user.username} 은 {invite.tenant.slug} 에 들 수 없다", code="one_tenant_only")


def test_app_refusal_leaves_the_invite_and_membership_untouched(
    hanbit: Tenant, clock: FixedClock
) -> None:
    boss, kim = member(hanbit, "boss", "owner"), member(hanbit, "kim", "viewer")
    _disable(boss, kim)
    clock.advance(60)
    created = _invite(boss)
    check = f"{__name__}.refuse_everyone"
    with (
        override_settings(SANDCORP_KIT=_perm(INVITE_CHECK=check)),
        pytest.raises(Conflict) as caught,
    ):
        _accept(kim.user, created.token)
    assert caught.value.code == "one_tenant_only"
    kim.refresh_from_db()
    assert (kim.status, _keys(kim)) == ("disabled", ["viewer"])
    assert _row(created.invite).used_at is None
    assert _accept(kim.user, created.token).joined


@pytest.mark.parametrize(
    ("iss", "kind", "has_user"),
    [("https://idp.test", "user", True), (SESSION_ISSUER, "user", False), ("kit", "system", False)],
)
def test_only_a_web_session_accepts(hanbit: Tenant, iss: str, kind: str, has_user: bool) -> None:
    created = _invite(member(hanbit, "boss", "owner"))
    kim = User.objects.create(username="kim")
    who = Principal(
        iss=iss,
        sub="1",
        kind=kind,  # type: ignore[arg-type]
        via="api",
        user_id=str(kim.pk) if has_user else None,
    )
    with pytest.raises(NotPermitted):
        invites.accept_invite(who, created.token)
    assert not Membership.objects.filter(user=kim).exists()


# 내보낸 시각 ------------------------------------------------------------------


def test_disabled_at_is_written_on_every_disabling_save(hanbit: Tenant, clock: FixedClock) -> None:
    kim = member(hanbit, "kim", status="disabled")
    assert kim.disabled_at == clock.at
    clock.advance(60)
    kim.status = Membership.Status.ACTIVE
    kim.save(update_fields=["status"])
    kim.refresh_from_db()
    assert kim.disabled_at == clock.at - timedelta(seconds=60)  # 되살려도 남는다
    kim.status = Membership.Status.DISABLED
    kim.save(update_fields=["status"])
    kim.refresh_from_db()
    assert kim.disabled_at == clock.at
