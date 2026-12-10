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


def test_start_rejects_provider_not_built_yet(sites: Sites, fakes: FakeProviders) -> None:
    answer = sites.staff(MANAGE).post(
        CONNECT, {"provider": "google"}, content_type="application/json", headers=HANBIT
    )
    assert answer.status_code == 400
    assert answer.json()["error"] == "mailbox_not_allowed"


# --- 콜백 성공 ---


def test_callback_saves_connection_with_sealed_tokens(sites: Sites, fakes: FakeProviders) -> None:
    manager = sites.staff(MANAGE)
    answer = connect(manager, fakes)
    assert (answer.status_code, answer["Location"]) == (302, CONNECTED)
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
    assert answer["Location"] == failed("state_mismatch")  # type: ignore[index]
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
    assert answer["Location"] == CONNECTED
    assert [row.tenant_id for row in live()] == [sites.hanbit.pk]


def test_callback_rejects_reuse(sites: Sites, fakes: FakeProviders) -> None:
    manager = sites.staff(MANAGE)
    query = fakes.authorize(start(manager), account="adele")
    assert callback(manager, query)["Location"] == CONNECTED
    assert callback(manager, query)["Location"] == failed("state_mismatch")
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
    assert answer["Location"] == failed("cancelled")
    assert live() == []


def test_other_provider_error_is_provider_error(sites: Sites, fakes: FakeProviders) -> None:
    manager = sites.staff(MANAGE)
    query = {"error": "server_error", "state": state_query(start(manager))["state"]}
    assert callback(manager, query)["Location"] == failed("provider_error")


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
    assert callback(manager, query)["Location"] == failed("provider_error")
    assert live() == []


def test_missing_scope_is_scope_missing_and_token_is_dropped(
    sites: Sites, fakes: FakeProviders
) -> None:
    manager = sites.staff(MANAGE)
    query = fakes.authorize(start(manager), account="adele")
    fakes.tamper["token_scope"] = "https://graph.microsoft.com/User.Read openid"
    assert callback(manager, query)["Location"] == failed("scope_missing")
    assert live() == []


# --- 계정 유일 ---


def test_account_connected_by_another_tenant_is_account_taken(
    sites: Sites, fakes: FakeProviders
) -> None:
    other = sites.staff(MANAGE, tenant=sites.dasom)
    assert connect(other, fakes, headers=DASOM)["Location"] == CONNECTED
    assert connect(sites.staff(MANAGE), fakes)["Location"] == failed("account_taken")
    assert [row.tenant_id for row in live()] == [sites.dasom.pk]
    denied = AuditEvent.objects.filter(action="mailbox.account_taken")
    assert [(e.kind, e.result, e.tenant_id, e.meta["reason"]) for e in denied] == [
        ("security", "denied", sites.hanbit.pk, "other_tenant")
    ]


def test_account_already_connected_in_the_same_tenant(sites: Sites, fakes: FakeProviders) -> None:
    manager = sites.staff(MANAGE)
    assert connect(manager, fakes)["Location"] == CONNECTED
    assert connect(manager, fakes)["Location"] == failed("already_connected")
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
