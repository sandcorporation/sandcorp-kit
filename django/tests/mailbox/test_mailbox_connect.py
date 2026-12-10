"""연결 시작·콜백 — state 결속, 계정 식별, 실패 이유(spec/modules/mailbox.md 「OAuth」).

입구 표 칸: 「OAuth 콜백(connect)」 줄의 테넌트 일치·state 결속·계정 유일·토큰 봉인·오류 가름,
그리고 시작 입구(`POST connect/`)의 권한·CSRF·입력."""

from __future__ import annotations

import hashlib
import urllib.parse
from datetime import timedelta

import pytest
from django.contrib.auth.models import User
from django.db import connection
from django.test import Client

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.core.clock import FixedClock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Membership
from sandcorp_kit.core.principal import SESSION_ISSUER, Principal
from sandcorp_kit.mailbox import service
from sandcorp_kit.mailbox.models import MailConnection, MailConnectState
from sandcorp_kit.mailbox.testing import FakeProviders
from sandcorp_kit.perm.models import Role, RoleAssignment
from tests.mailbox.conftest import Sites
from tests.mailbox.flow import (
    ADELE,
    BOB,
    CALLBACK,
    CONNECT,
    DASOM,
    HANBIT,
    RETURN_URL,
    callback,
    connect,
    landing,
    start,
)
from tests.people import login, member

pytestmark = pytest.mark.django_db

MANAGE = "mailbox.manage"
CONNECTED = f"{RETURN_URL}?mailbox=connected"


def failed(reason: str) -> str:
    return f"{RETURN_URL}?mailbox=error&reason={reason}"


def live() -> list[MailConnection]:
    return list(MailConnection._base_manager.order_by("pk"))


def state_query(url: str) -> dict[str, str]:
    return dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))


# --- 시작 입구 ---


def test_start_returns_authorize_url_and_binds_state(
    sites: Sites, fakes: FakeProviders, clock: FixedClock
) -> None:
    manager = sites.staff(MANAGE)
    url = start(manager)
    query = state_query(url)
    assert url.startswith(
        "https://login.fake-microsoft.example/organizations/oauth2/v2.0/authorize?"
    )
    assert query["response_type"] == "code"
    assert query["redirect_uri"] == "https://demo.example.com/kit/mailbox/oauth/callback/"
    assert query["scope"] == "openid offline_access User.Read Mail.Send"
    nonce, _, signature = query["state"].partition(".")
    assert signature
    row = MailConnectState.objects.get(nonce=nonce)
    assert row.tenant_id == sites.hanbit.pk
    assert row.started_by == str(User.objects.get(username="kim_hanbit").pk)
    assert row.session_hash == hashlib.sha256(str(manager.session.session_key).encode()).hexdigest()
    assert (row.provider, row.intent, row.used_at) == ("microsoft", "connect", None)
    assert row.expires_at == clock.at + timedelta(minutes=10)


def test_start_rejects_without_scope(sites: Sites, fakes: FakeProviders) -> None:
    answer = sites.staff("mailbox.read").post(
        CONNECT, {"provider": "microsoft"}, content_type="application/json", headers=HANBIT
    )
    assert answer.status_code == 403
    assert not MailConnectState.objects.exists()


def test_start_rejects_anonymous(sites: Sites, fakes: FakeProviders) -> None:
    answer = Client().post(
        CONNECT, {"provider": "microsoft"}, content_type="application/json", headers=HANBIT
    )
    assert answer.status_code == 401


def test_start_rejects_missing_csrf_token(sites: Sites, fakes: FakeProviders) -> None:
    sites.staff(MANAGE)
    strict = Client(enforce_csrf_checks=True)
    strict.force_login(User.objects.get(username="kim_hanbit"))
    answer = strict.post(
        CONNECT, {"provider": "microsoft"}, content_type="application/json", headers=HANBIT
    )
    assert answer.status_code == 403
    assert not MailConnectState.objects.exists()


@pytest.mark.parametrize("body", [{}, {"provider": "yahoo"}, {"provider": "microsoft", "x": 1}])
def test_start_rejects_bad_body(
    sites: Sites, fakes: FakeProviders, body: dict[str, object]
) -> None:
    answer = sites.staff(MANAGE).post(
        CONNECT, body, content_type="application/json", headers=HANBIT
    )
    assert answer.status_code == 400
    assert not MailConnectState.objects.exists()


# --- 콜백 성공 ---


def test_callback_saves_connection_with_sealed_tokens(sites: Sites, fakes: FakeProviders) -> None:
    manager = sites.staff(MANAGE)
    answer = connect(manager, fakes)
    assert (answer.status_code, landing(answer["Location"])) == (302, CONNECTED)
    (row,) = live()
    assert row.tenant_id == sites.hanbit.pk
    assert (row.provider, row.address, row.account_id) == (
        "microsoft",
        ADELE.mail,
        ADELE.account_id,
    )
    assert row.live_account_key == f"microsoft:{ADELE.account_id}"
    assert row.status == "connected"
    assert row.scopes == ["openid", "User.Read", "Mail.Send"]
    assert row.connected_by == str(User.objects.get(username="kim_hanbit").pk)
    (access,) = fakes.access
    (refresh,) = fakes.refresh
    assert (row.access_token, row.refresh_token) == (access, refresh)
    with connection.cursor() as cursor:
        cursor.execute("SELECT access_token, refresh_token FROM kit_mailbox_mailconnection")
        (stored,) = cursor.fetchall()
    assert access not in "".join(stored)
    assert refresh not in "".join(stored)
    saved = AuditEvent.objects.filter(action="mailbox.connected")
    assert [(e.target_id, e.tenant_id) for e in saved] == [(row.pk, sites.hanbit.pk)]


def test_address_falls_back_to_user_principal_name(sites: Sites, fakes: FakeProviders) -> None:
    connect(sites.staff(MANAGE), fakes, account="bob")
    (row,) = live()
    assert (row.address, row.account_id) == (BOB.upn, BOB.account_id)


# --- state 결속(콜백이 틀리면 만든 줄이 없고 state_mismatch) ---


def mismatch(answer: object) -> None:
    assert landing(answer["Location"]) == failed("state_mismatch")  # type: ignore[index]
    assert live() == []


def test_callback_rejects_wrong_signature(sites: Sites, fakes: FakeProviders) -> None:
    manager = sites.staff(MANAGE)
    query = fakes.authorize(start(manager), account="adele")
    nonce, _, _ = query["state"].partition(".")
    mismatch(callback(manager, {**query, "state": f"{nonce}.{'0' * 64}"}))


@pytest.mark.parametrize("state", ["", "no-dot", ".", "a.", ".b", "nonce.sig"])
def test_callback_rejects_malformed_state(sites: Sites, fakes: FakeProviders, state: str) -> None:
    manager = sites.staff(MANAGE)
    mismatch(callback(manager, {"code": "x", "state": state}))
    assert not MailConnectState.objects.exclude(used_at=None).exists()


def test_callback_rejects_other_session_of_the_same_user(
    sites: Sites, fakes: FakeProviders
) -> None:
    manager = member(sites.hanbit, "kim", _role(sites))
    first, second = login(manager), login(manager)
    mismatch(callback(second, fakes.authorize(start(first), account="adele")))


def test_callback_rejects_other_user(sites: Sites, fakes: FakeProviders) -> None:
    query = fakes.authorize(start(sites.staff(MANAGE, name="kim")), account="adele")
    mismatch(callback(sites.staff(MANAGE, name="lee"), query))


def test_callback_rejects_user_of_another_tenant(sites: Sites, fakes: FakeProviders) -> None:
    query = fakes.authorize(start(sites.staff(MANAGE)), account="adele")
    mismatch(callback(sites.staff(MANAGE, tenant=sites.dasom), query))


def test_callback_takes_the_tenant_from_the_state_only(sites: Sites, fakes: FakeProviders) -> None:
    """두 테넌트의 구성원이 한빛에서 시작하고 요청 머리는 다솜이어도 줄은 한빛에 생긴다."""
    manager = member(sites.hanbit, "kim", _role(sites))
    both = Membership.objects.create(
        tenant=sites.dasom, user=manager.user, status=Membership.Status.ACTIVE
    )
    role = Role.objects.create(tenant=sites.dasom, key="mbx_dasom", name="d", scopes=[MANAGE])
    RoleAssignment.objects.create(membership=both, role=role)
    client = login(manager)
    answer = client.get(CALLBACK, fakes.authorize(start(client), account="adele"), headers=DASOM)
    assert landing(answer["Location"]) == CONNECTED
    assert [row.tenant_id for row in live()] == [sites.hanbit.pk]


def test_callback_rejects_reuse(sites: Sites, fakes: FakeProviders) -> None:
    manager = sites.staff(MANAGE)
    query = fakes.authorize(start(manager), account="adele")
    assert landing(callback(manager, query)["Location"]) == CONNECTED
    assert landing(callback(manager, query)["Location"]) == failed("state_mismatch")
    assert len(live()) == 1


def test_callback_rejects_expired_state(
    sites: Sites, fakes: FakeProviders, clock: FixedClock
) -> None:
    manager = sites.staff(MANAGE)
    query = fakes.authorize(start(manager), account="adele")
    clock.advance(10 * 60)
    mismatch(callback(manager, query))


def test_callback_rejects_when_the_scope_was_taken_away(sites: Sites, fakes: FakeProviders) -> None:
    manager = sites.staff(MANAGE)
    query = fakes.authorize(start(manager), account="adele")
    RoleAssignment.objects.all().delete()
    mismatch(callback(manager, query))


def test_service_rejects_session_principal_of_someone_else(
    sites: Sites, fakes: FakeProviders
) -> None:
    manager = sites.staff(MANAGE)
    query = fakes.authorize(start(manager), account="adele")
    other = Principal(
        iss=SESSION_ISSUER,
        sub="9999",
        kind="user",
        via="web",
        user_id="9999",
        tenant_id=sites.hanbit.pk,
    )
    target = service.finish_callback(
        query, session_key=manager.session.session_key, principal_of=lambda: other
    )
    assert target == failed("state_mismatch")
    assert live() == []


# --- 실패 이유 ---


def test_user_cancel_is_cancelled(sites: Sites, fakes: FakeProviders) -> None:
    manager = sites.staff(MANAGE)
    answer = callback(manager, fakes.authorize(start(manager), account="adele", deny=True))
    assert landing(answer["Location"]) == failed("cancelled")
    assert live() == []


def test_other_provider_error_is_provider_error(sites: Sites, fakes: FakeProviders) -> None:
    manager = sites.staff(MANAGE)
    query = {"error": "server_error", "state": state_query(start(manager))["state"]}
    assert landing(callback(manager, query)["Location"]) == failed("provider_error")


@pytest.mark.parametrize(
    "tamper",
    [{"token_error": 400}, {"token_error": 503}, {"me_status": 500}, {"network_down": True}],
)
def test_exchange_or_profile_failure_is_provider_error(
    sites: Sites, fakes: FakeProviders, tamper: dict[str, object]
) -> None:
    manager = sites.staff(MANAGE)
    query = fakes.authorize(start(manager), account="adele")
    fakes.tamper.update(tamper)
    assert landing(callback(manager, query)["Location"]) == failed("provider_error")
    assert live() == []


def test_missing_scope_is_scope_missing_and_token_is_dropped(
    sites: Sites, fakes: FakeProviders
) -> None:
    manager = sites.staff(MANAGE)
    query = fakes.authorize(start(manager), account="adele")
    fakes.tamper["token_scope"] = "https://graph.microsoft.com/User.Read openid"
    assert landing(callback(manager, query)["Location"]) == failed("scope_missing")
    assert live() == []


# --- 계정 유일 ---


def test_account_connected_by_another_tenant_is_account_taken(
    sites: Sites, fakes: FakeProviders
) -> None:
    other = sites.staff(MANAGE, tenant=sites.dasom)
    assert landing(connect(other, fakes, headers=DASOM)["Location"]) == CONNECTED
    assert landing(connect(sites.staff(MANAGE), fakes)["Location"]) == failed("account_taken")
    assert [row.tenant_id for row in live()] == [sites.dasom.pk]
    denied = AuditEvent.objects.filter(action="mailbox.account_taken")
    assert [(e.kind, e.result, e.tenant_id, e.meta["reason"]) for e in denied] == [
        ("security", "denied", sites.hanbit.pk, "other_tenant")
    ]


def test_account_already_connected_in_the_same_tenant(sites: Sites, fakes: FakeProviders) -> None:
    manager = sites.staff(MANAGE)
    assert landing(connect(manager, fakes)["Location"]) == CONNECTED
    assert landing(connect(manager, fakes)["Location"]) == failed("already_connected")
    assert len(live()) == 1


def test_connection_rows_are_invisible_to_the_other_tenant(
    sites: Sites, fakes: FakeProviders
) -> None:
    connect(sites.staff(MANAGE), fakes)
    with with_tenant(sites.dasom):
        assert not MailConnection.objects.exists()
    with with_tenant(sites.hanbit):
        assert MailConnection.objects.count() == 1


def _role(sites: Sites) -> str:
    Role.objects.create(tenant=sites.hanbit, key="mbx_manager", name="m", scopes=[MANAGE])
    return "mbx_manager"


# --- 유일 제약 경합(`kit_mailbox_live_account`) ---


def _line(tenant_id: str, key: str | None, account: str = "x") -> MailConnection:
    return MailConnection(
        tenant_id=tenant_id,
        provider="microsoft",
        address=f"{account}@example.com",
        account_id=account,
        live_account_key=key,
        connected_by="1",
        connected_at=FixedClock().at,
    )


def test_the_unique_constraint_refuses_a_second_live_row_and_lets_nulls_through(
    sites: Sites,
) -> None:
    from django.db import IntegrityError, transaction

    with with_tenant(sites.hanbit):
        _line(sites.hanbit.pk, "microsoft:one", "a").save(force_insert=True)
        _line(sites.hanbit.pk, None, "c").save(force_insert=True)
    with with_tenant(sites.dasom):
        with pytest.raises(IntegrityError), transaction.atomic():
            _line(sites.dasom.pk, "microsoft:one", "b").save(force_insert=True)  # 전체 유일
        _line(sites.dasom.pk, None, "d").save(force_insert=True)  # null 은 여럿(해제한 줄)
    assert MailConnection._base_manager.count() == 3


@pytest.mark.parametrize("rival_tenant", ["dasom", "hanbit"])
def test_a_row_slipped_in_after_the_lookup_ends_the_callback_as_account_taken(
    sites: Sites,
    fakes: FakeProviders,
    monkeypatch: pytest.MonkeyPatch,
    rival_tenant: str,
) -> None:
    """사전 조회(`live_account_key` 있나)를 지난 뒤 같은 계정 줄이 먼저 들어간다 — 유일 제약이
    막고 콜백은 `account_taken` 으로 끝나며 줄은 먼저 들어간 하나뿐이다."""
    from sandcorp_kit.mailbox.states import CONNECTIONS

    manager = sites.staff(MANAGE)
    query = fakes.authorize(start(manager), account="adele")
    owner = getattr(sites, rival_tenant)
    real = CONNECTIONS.check_initial

    def slip_in(*args: object, **kwargs: object) -> None:
        real(*args, **kwargs)  # type: ignore[arg-type]
        monkeypatch.setattr(CONNECTIONS, "check_initial", real)
        with with_tenant(owner):  # 조회 뒤·저장 앞 — 다른 요청이 같은 계정을 저장했다
            _line(owner.pk, f"microsoft:{ADELE.account_id}", "rival").save(force_insert=True)

    monkeypatch.setattr(CONNECTIONS, "check_initial", slip_in)
    assert landing(callback(manager, query)["Location"]) == failed("account_taken")
    (only,) = live()
    assert (only.address, only.tenant_id) == ("rival@example.com", owner.pk)
    assert AuditEvent.objects.filter(action="mailbox.connected").count() == 0


@pytest.mark.parametrize("how", ["cancel", "provider_error"])
def test_resending_the_state_after_a_cancel_or_provider_error_is_a_state_mismatch(
    sites: Sites, fakes: FakeProviders, how: str
) -> None:
    manager = sites.staff(MANAGE)
    state = state_query(start(manager))["state"]
    first = {"error": "access_denied" if how == "cancel" else "server_error", "state": state}
    assert landing(callback(manager, first)["Location"]) == failed(
        "cancelled" if how == "cancel" else "provider_error"
    )
    assert landing(callback(manager, first)["Location"]) == failed(
        "state_mismatch"
    )  # 같은 state 는 한 번
    again = fakes.authorize(start(manager), account="adele")  # 새 시작은 그대로 된다
    assert landing(callback(manager, again)["Location"]) == CONNECTED


def test_starting_clears_expired_and_used_states_and_keeps_the_live_ones(
    sites: Sites, fakes: FakeProviders, clock: FixedClock
) -> None:
    manager = sites.staff(MANAGE)
    start(manager)  # 만료될 것
    used = state_query(start(manager))["state"]
    callback(manager, {"error": "access_denied", "state": used})  # 쓴 것
    assert MailConnectState.objects.count() == 2
    clock.advance(10 * 60)
    live_one = state_query(start(manager))["state"].partition(".")[0]  # 이때 만료·쓴 줄을 치운다
    assert list(MailConnectState.objects.values_list("nonce", flat=True)) == [live_one]
    assert landing(
        callback(manager, {"error": "access_denied", "state": used})["Location"]
    ) == failed("state_mismatch")
