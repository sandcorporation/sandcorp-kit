"""초대 겹침 — 두 연결(PostgreSQL·MySQL). SQLite 는 행 잠금이 없어 건너뛴다.

첫 연결이 쓰기를 마치고 커밋하기 전에 멈춘 사이 둘째를 시작해, 둘째가 행 잠금을 기다리는 것을
본 뒤에 첫 연결이 커밋한다(고정 대기 없음).
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from typing import cast

import pytest
from django.conf import settings
from django.contrib.auth.models import User
from django.db import connection
from django.test import override_settings

from sandcorp_kit.audit.record import record_change
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import Conflict
from sandcorp_kit.core.models import Membership, Tenant
from sandcorp_kit.core.principal import SESSION_ISSUER, Principal
from sandcorp_kit.perm import invites
from sandcorp_kit.perm.effective import membership_scopes
from sandcorp_kit.perm.models import Invite, RoleAssignment
from tests.people import member
from tests.state_backends import wait_blocked

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture(autouse=True)
def _server_db() -> None:
    if connection.vendor == "sqlite":
        pytest.skip("SQLite 는 행 잠금이 없다 — PostgreSQL·MySQL 칸에서 돈다")


def one_tenant_only(invite: Invite, user: User) -> None:
    others = Membership.objects.filter(user=user, status=Membership.Status.ACTIVE)
    if others.exclude(tenant=invite.tenant).exists():
        raise Conflict("이미 다른 곳에 속해 있다", code="one_tenant_only")


@pytest.fixture(autouse=True)
def _policy() -> Iterator[None]:
    declared = cast(dict[str, object], settings.SANDCORP_KIT["PERM"])
    perm = {**declared, "INVITE_CHECK": f"{__name__}.one_tenant_only"}
    with override_settings(SANDCORP_KIT={**settings.SANDCORP_KIT, "PERM": perm}):
        yield


def _owner(slug: str) -> Membership:
    tenant = Tenant.objects.create(slug=slug, name=slug)
    return member(tenant, f"boss-{slug}", "owner")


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


def _invite(by: Membership) -> invites.CreatedInvite:
    with with_tenant(by.tenant):
        return invites.create_invite(_who(by), "staff")


def _accepting(user: User, token: str) -> Callable[[], object]:
    who = Principal(
        iss=SESSION_ISSUER, sub=str(user.pk), kind="user", via="web", user_id=str(user.pk)
    )
    return lambda: invites.accept_invite(who, token)


def _canceling(by: Membership, invite_id: int) -> Callable[[], object]:
    who = _who(by)

    def call() -> object:
        with with_tenant(by.tenant):
            return invites.cancel_invite(who, invite_id)

    return call


def _overlap(
    monkeypatch: pytest.MonkeyPatch,
    first: Callable[[], object],
    second: Callable[[], object],
) -> tuple[object, object]:
    """(첫째, 둘째)의 결과(값 또는 예외). 둘째는 첫째의 커밋 전에 시작해 잠금에서 기다린다."""
    held, finished = threading.Event(), threading.Event()
    waited: list[bool] = []
    out: list[object] = [None, None]

    def recording(action: str, **kwargs: object) -> None:
        record_change(action, **kwargs)  # type: ignore[arg-type]
        first_write = action in ("perm.invite.accepted", "perm.invite.canceled")
        if first_write and not held.is_set():
            held.set()
            waited.append(wait_blocked(finished.is_set, timeout=5))

    monkeypatch.setattr(invites, "record_change", recording)

    def run(index: int, call: Callable[[], object]) -> None:
        try:
            out[index] = call()
        except Exception as error:  # 결과로 돌려준다
            out[index] = error
        finally:
            if index == 1:
                finished.set()
            connection.close()

    one = threading.Thread(target=run, args=(0, first))
    two = threading.Thread(target=run, args=(1, second))
    one.start()
    assert held.wait(5), out[0]
    two.start()
    for thread in (one, two):
        thread.join(8)
        assert not thread.is_alive()
    assert waited == [True], f"둘째가 잠금을 기다리지 않았다: {out}"
    return out[0], out[1]


def _reason(outcome: object) -> str:
    assert isinstance(outcome, invites.InviteUnusable), outcome
    return outcome.extra["reason"]


def test_two_people_accept_and_only_one_gets_in(monkeypatch: pytest.MonkeyPatch) -> None:
    boss = _owner("hanbit")
    token = _invite(boss).token
    kim, lee = User.objects.create(username="kim"), User.objects.create(username="lee")

    won, lost = _overlap(monkeypatch, _accepting(kim, token), _accepting(lee, token))

    assert isinstance(won, invites.AcceptedInvite) and won.joined
    assert _reason(lost) == "used"
    assert Membership.objects.filter(user__in=[kim, lee]).get().user_id == kim.pk


def test_one_person_double_clicks(monkeypatch: pytest.MonkeyPatch) -> None:
    token = _invite(_owner("hanbit")).token
    kim = User.objects.create(username="kim")

    first, second = _overlap(monkeypatch, _accepting(kim, token), _accepting(kim, token))

    assert isinstance(first, invites.AcceptedInvite) and first.joined
    assert isinstance(second, invites.AcceptedInvite) and not second.joined
    assert RoleAssignment.objects.filter(membership__user=kim).count() == 1


def test_cancel_after_accept_has_started_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    boss = _owner("hanbit")
    created = _invite(boss)
    kim = User.objects.create(username="kim")

    accepted, canceled = _overlap(
        monkeypatch, _accepting(kim, created.token), _canceling(boss, created.invite.pk)
    )

    assert isinstance(accepted, invites.AcceptedInvite) and accepted.joined
    assert _reason(canceled) == "used"
    with with_tenant(boss.tenant):
        assert Invite.objects.filter(canceled_at__isnull=True).count() == 1


def test_accept_after_cancel_has_started_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    boss = _owner("hanbit")
    created = _invite(boss)
    kim = User.objects.create(username="kim")

    canceled, accepted = _overlap(
        monkeypatch, _canceling(boss, created.invite.pk), _accepting(kim, created.token)
    )

    assert isinstance(canceled, Invite)
    assert _reason(accepted) == "canceled"
    assert not Membership.objects.filter(user=kim).exists()


def test_policy_sees_the_other_accept_of_the_same_person(monkeypatch: pytest.MonkeyPatch) -> None:
    """서로 다른 테넌트의 초대 둘 — 초대 행 잠금만으로는 둘 다 정책을 지난다."""
    one, two = _invite(_owner("hanbit")).token, _invite(_owner("saebom")).token
    kim = User.objects.create(username="kim")

    first, second = _overlap(monkeypatch, _accepting(kim, one), _accepting(kim, two))

    assert isinstance(first, invites.AcceptedInvite) and first.joined
    assert isinstance(second, Conflict) and second.code == "one_tenant_only", second
    assert Membership.objects.filter(user=kim).count() == 1
