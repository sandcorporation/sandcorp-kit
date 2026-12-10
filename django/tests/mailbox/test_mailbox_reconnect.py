"""다시 연결(`POST <id>/reconnect/` + 콜백 ⑤ 의 reconnect 길)과 끊기(`POST <id>/disconnect/`·
`disconnect()`)·관리 명령 `kit_mailbox` (spec/modules/mailbox.md 「OAuth」「끊기」).

입구 표 칸: 「콜백(reconnect)」 열(테넌트 일치·state 결속·같은 계정·토큰 봉인·갱신 잠금·오류 가름),
「끊기」 열(테넌트·스코프·키 null·지움·철회 실패 무시), 「관리 명령」 열."""

from __future__ import annotations

import json
import urllib.parse
from datetime import timedelta
from io import StringIO

import pytest
from django.contrib.auth.models import User
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.test import Client

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.core.clock import FixedClock, now
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import NotFound, NotPermitted
from sandcorp_kit.core.models import Outbox
from sandcorp_kit.core.ops import system_principal
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.mailbox import service
from sandcorp_kit.mailbox.models import MailConnection, MailConnectState
from sandcorp_kit.mailbox.service import disconnect, ensure_access, send_mime
from sandcorp_kit.mailbox.states import CONNECTIONS
from sandcorp_kit.mailbox.testing import GOOGLE_CLIENT_SECRET, FakeProviders
from tests.mailbox.conftest import Sites
from tests.mailbox.flow import (
    DASOM,
    GINA,
    RETURN_URL,
    callback,
    connect,
    disconnect_post,
    landing,
    reconnect_start,
    start,
)

pytestmark = pytest.mark.django_db

MANAGE = "mailbox.manage"
CONNECTED = f"{RETURN_URL}?mailbox=connected"
BOTH = [("microsoft", "adele", "bob"), ("google", "gina", "hana")]
MIME = b"From: a@example.com\r\nTo: kim@example.com\r\nSubject: a\r\n\r\nb\r\n"


def failed(reason: str) -> str:
    return f"{RETURN_URL}?mailbox=error&reason={reason}"


def the_line() -> MailConnection:
    return MailConnection._base_manager.get()


def authorize_url(answer: object) -> str:
    assert answer.status_code == 200, answer.content  # type: ignore[attr-defined]
    url: str = answer.json()["authorize_url"]  # type: ignore[attr-defined]
    return url


def invalidate(sites: Sites, line: MailConnection) -> None:
    with with_tenant(sites.hanbit):
        CONNECTIONS.transition_or_raise(
            MailConnection.objects, line.pk, "mark_invalid", reason="invalid_grant", reason_at=now()
        )


def secrets_of(line: MailConnection) -> tuple[str, str]:
    return line.access_token, line.refresh_token


# --- 다시 연결 시작 ---


@pytest.mark.parametrize(("provider", "account", "_other"), BOTH)
def test_start_reconnect_binds_state_to_the_line_and_asks_for_its_scopes(
    sites: Sites, fakes: FakeProviders, provider: str, account: str, _other: str
) -> None:
    manager = sites.staff(MANAGE)
    connect(manager, fakes, account, provider=provider)
    line = the_line()
    url = authorize_url(reconnect_start(manager, line.pk))
    query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
    held = " ".join(line.scopes)
    expected = f"offline_access {held}" if provider == "microsoft" else held
    assert query["scope"] == expected
    nonce, _, signature = query["state"].partition(".")
    assert signature
    row = MailConnectState.objects.get(nonce=nonce)
    assert (row.intent, row.connection_id, row.tenant_id) == ("reconnect", line.pk, sites.hanbit.pk)
    assert (row.provider, row.used_at) == (provider, None)


def test_start_reconnect_is_refused_for_the_wrong_caller_or_line(
    sites: Sites, fakes: FakeProviders
) -> None:
    manager = sites.staff(MANAGE)
    connect(manager, fakes)
    line = the_line()
    assert reconnect_start(sites.staff("mailbox.read", name="ro"), line.pk).status_code == 403
    assert reconnect_start(Client(), line.pk).status_code == 401
    strict = Client(enforce_csrf_checks=True)
    strict.force_login(User.objects.get(username="kim_hanbit"))
    assert reconnect_start(strict, line.pk).status_code == 403
    # 다른 테넌트의 줄·없는 줄은 있는지도 알리지 않는다.
    other = sites.staff(MANAGE, tenant=sites.dasom)
    assert reconnect_start(other, line.pk, DASOM).status_code == 404
    assert reconnect_start(manager, "01HNOSUCHLINE").status_code == 404
    assert not MailConnectState.objects.filter(intent="reconnect").exists()


def test_start_reconnect_of_a_disconnected_line_is_not_allowed(
    sites: Sites, fakes: FakeProviders
) -> None:
    manager = sites.staff(MANAGE)
    connect(manager, fakes)
    with with_tenant(sites.hanbit):
        disconnect(_admin(), the_line().pk)
    answer = reconnect_start(manager, the_line().pk)
    assert (answer.status_code, answer.json()["error"]) == (400, "mailbox_not_allowed")
    assert not MailConnectState.objects.filter(intent="reconnect").exists()


def _admin() -> Principal:
    return system_principal("cli:test", "cli")


# --- 콜백 ⑤ reconnect ---


@pytest.mark.parametrize(("provider", "account", "_other"), BOTH)
def test_same_account_writes_tokens_expiry_and_scopes_and_keeps_a_connected_line(
    sites: Sites, fakes: FakeProviders, clock: FixedClock, provider: str, account: str, _other: str
) -> None:
    manager = sites.staff(MANAGE)
    connect(manager, fakes, account, provider=provider)
    old = the_line()
    clock.advance(1000)
    url = authorize_url(reconnect_start(manager, old.pk))
    fakes.tamper["token_scope"] = " ".join(old.scopes) + (
        " https://graph.microsoft.com/Mail.Read" if provider == "microsoft" else ""
    )
    answer = callback(manager, fakes.authorize(url, account=account))
    assert landing(answer["Location"]) == CONNECTED
    line = the_line()
    assert line.pk == old.pk
    assert secrets_of(line) != secrets_of(old)
    assert line.access_expires_at == clock.at + timedelta(seconds=3599)
    assert line.status == "connected"
    if provider == "microsoft":
        assert line.scopes == [*old.scopes, "Mail.Read"]
    assert line.live_account_key == old.live_account_key
    assert MailConnection._base_manager.count() == 1
    assert AuditEvent.objects.filter(action="mailbox.reconnected", target_id=old.pk).count() == 1
    with connection.cursor() as cursor:  # 봉인해서 쓴다
        cursor.execute("SELECT access_token, refresh_token FROM kit_mailbox_mailconnection")
        stored = "".join(cursor.fetchone())
    assert not any(token in stored for token in secrets_of(line))


@pytest.mark.parametrize(("provider", "account", "_other"), BOTH)
def test_reconnect_brings_a_needs_reconnect_line_back_and_clears_the_reason(
    sites: Sites, fakes: FakeProviders, clock: FixedClock, provider: str, account: str, _other: str
) -> None:
    manager = sites.staff(MANAGE)
    connect(manager, fakes, account, provider=provider)
    old = the_line()
    invalidate(sites, old)
    assert the_line().status == "needs_reconnect"
    url = authorize_url(reconnect_start(manager, old.pk))
    assert (
        landing(callback(manager, fakes.authorize(url, account=account))["Location"]) == CONNECTED
    )
    line = the_line()
    assert (line.status, line.reason, line.reason_at) == ("connected", "", None)
    clock.advance(3600)
    with with_tenant(sites.hanbit):  # 새 토큰으로 다시 일한다
        assert ensure_access(MailConnection.objects.get())
        send_mime(MailConnection.objects.get(), MIME)
    assert len(fakes.sent) == 1


@pytest.mark.parametrize(("provider", "account", "other"), BOTH)
def test_another_account_is_refused_and_nothing_is_written(
    sites: Sites, fakes: FakeProviders, provider: str, account: str, other: str
) -> None:
    manager = sites.staff(MANAGE)
    connect(manager, fakes, account, provider=provider)
    old = the_line()
    invalidate(sites, old)
    before = the_line()
    url = authorize_url(reconnect_start(manager, old.pk))
    answer = callback(manager, fakes.authorize(url, account=other))
    assert landing(answer["Location"]) == failed("account_mismatch")
    line = the_line()
    assert (line.status, line.reason) == ("needs_reconnect", "invalid_grant")
    assert secrets_of(line) == secrets_of(before)
    assert not AuditEvent.objects.filter(action="mailbox.reconnected").exists()
    assert MailConnection._base_manager.count() == 1


def test_account_of_the_same_id_under_the_other_provider_is_another_account(
    sites: Sites, fakes: FakeProviders
) -> None:
    manager = sites.staff(MANAGE)
    connect(manager, fakes, "adele")
    url = authorize_url(reconnect_start(manager, the_line().pk))
    # 줄의 공급자가 authorize 주소를 정한다 — 다른 공급자 계정을 고르게 할 수 없다.
    assert "login.fake-microsoft.example" in url


@pytest.mark.parametrize("failure", ["cancelled", "provider_error", "scope_missing"])
def test_reconnect_failures_leave_the_line_alone(
    sites: Sites, fakes: FakeProviders, failure: str
) -> None:
    manager = sites.staff(MANAGE)
    connect(manager, fakes)
    before = the_line()
    url = authorize_url(reconnect_start(manager, before.pk))
    if failure == "cancelled":
        query = fakes.authorize(url, account="adele", deny=True)
    else:
        query = fakes.authorize(url, account="adele")
        if failure == "provider_error":
            fakes.tamper["token_error"] = 500
        else:
            fakes.tamper["token_scope"] = "openid https://graph.microsoft.com/User.Read"
    assert landing(callback(manager, query)["Location"]) == failed(failure)
    assert secrets_of(the_line()) == secrets_of(before)
    assert not AuditEvent.objects.filter(action="mailbox.reconnected").exists()


def test_reconnect_state_is_bound_like_connect(sites: Sites, fakes: FakeProviders) -> None:
    manager = sites.staff(MANAGE)
    connect(manager, fakes)
    line = the_line()
    before = secrets_of(line)
    url = authorize_url(reconnect_start(manager, line.pk))
    query = fakes.authorize(url, account="adele")
    # 다른 사람·다른 테넌트 사람이 받으면 거부, 처음 사람은 한 번만.
    assert landing(callback(sites.staff(MANAGE, name="lee"), query)["Location"]) == failed(
        "state_mismatch"
    )
    again = fakes.authorize(authorize_url(reconnect_start(manager, line.pk)), account="adele")
    assert landing(callback(sites.staff(MANAGE, tenant=sites.dasom), again)["Location"]) == failed(
        "state_mismatch"
    )
    assert secrets_of(the_line()) == before
    third = fakes.authorize(authorize_url(reconnect_start(manager, line.pk)), account="adele")
    assert landing(callback(manager, third)["Location"]) == CONNECTED
    assert landing(callback(manager, third)["Location"]) == failed("state_mismatch")  # 재사용


def test_expired_reconnect_state_is_refused(
    sites: Sites, fakes: FakeProviders, clock: FixedClock
) -> None:
    manager = sites.staff(MANAGE)
    connect(manager, fakes)
    before = secrets_of(the_line())
    url = authorize_url(reconnect_start(manager, the_line().pk))
    clock.advance(601)
    answer = callback(manager, fakes.authorize(url, account="adele"))
    assert landing(answer["Location"]) == failed("state_mismatch")
    assert secrets_of(the_line()) == before


def test_state_of_one_tenant_cannot_write_a_line_of_another(
    sites: Sites, fakes: FakeProviders
) -> None:
    """줄 tenant == state.tenant — 시작을 우회해 만든 state 도 다른 테넌트 줄에는 쓰지 못한다."""
    connect(sites.staff(MANAGE), fakes)
    line = the_line()
    before = secrets_of(line)
    forger = sites.staff(MANAGE, tenant=sites.dasom, name="park")
    forger.get("/kit/mailbox/oauth/callback/")  # 세션 만들기
    nonce = "forged-nonce"
    MailConnectState.objects.create(
        nonce=nonce,
        tenant=sites.dasom,
        started_by=str(User.objects.get(username="park_dasom").pk),
        session_hash=service.session_hash(forger.session.session_key),
        provider="microsoft",
        intent="reconnect",
        connection=line,
        expires_at=now() + timedelta(minutes=10),
    )
    query = fakes.authorize(start(forger, DASOM).replace("state=", "x="), account="adele")
    query["state"] = f"{nonce}.{service._sign(nonce)}"
    assert landing(callback(forger, query)["Location"]) == failed("state_mismatch")
    assert secrets_of(the_line()) == before
    assert the_line().tenant_id == sites.hanbit.pk


def test_line_disconnected_after_the_start_is_not_written(
    sites: Sites, fakes: FakeProviders
) -> None:
    manager = sites.staff(MANAGE)
    connect(manager, fakes)
    url = authorize_url(reconnect_start(manager, the_line().pk))
    query = fakes.authorize(url, account="adele")
    with with_tenant(sites.hanbit):
        disconnect(_admin(), the_line().pk)
    assert landing(callback(manager, query)["Location"]) == failed("state_mismatch")
    line = the_line()
    assert (line.status, line.refresh_token, line.access_token) == ("disconnected", "", "")


# --- 끊기 ---


@pytest.mark.parametrize(("provider", "account", "_other"), BOTH)
def test_disconnect_clears_tokens_and_frees_the_account(
    sites: Sites, fakes: FakeProviders, provider: str, account: str, _other: str
) -> None:
    manager = sites.staff(MANAGE)
    connect(manager, fakes, account, provider=provider)
    old = the_line()
    answer = disconnect_post(manager, old.pk)
    assert (answer.status_code, answer.json()) == (200, {"id": old.pk, "status": "disconnected"})
    line = the_line()
    assert (line.status, line.live_account_key) == ("disconnected", None)
    assert (line.access_token, line.refresh_token, line.access_expires_at) == ("", "", None)
    with connection.cursor() as cursor:
        cursor.execute("SELECT access_token, refresh_token FROM kit_mailbox_mailconnection")
        stored = "".join(cursor.fetchone())
    assert not any(token in stored for token in secrets_of(old))
    (event,) = AuditEvent.objects.filter(action="mailbox.disconnected")
    assert event.meta["provider"] == provider
    assert event.meta.get("revoked") == (True if provider == "google" else None)
    revoked_calls = [call for call in fakes.calls if call.target.endswith("/revoke")]
    if provider == "google":
        assert fakes.revoked == [GINA]
        assert old.refresh_token not in fakes.refresh
    else:  # Microsoft 는 앱 단위 철회 API 가 없다 — 부르지 않는다
        assert revoked_calls == [] and fakes.revoked == []
    # 끊은 줄은 일하지 않고, 계정은 다시 연결할 수 있다.
    before = len(fakes.calls)
    with with_tenant(sites.hanbit):
        for call in (ensure_access, lambda row: send_mime(row, MIME)):
            with pytest.raises(NotPermitted) as caught:
                call(MailConnection.objects.get())
            assert caught.value.code == "mailbox_disconnected"
    assert len(fakes.calls) == before
    assert landing(connect(manager, fakes, account, provider=provider)["Location"]) == CONNECTED


@pytest.mark.parametrize("breakage", [{"revoke_status": 400}, {"network_down": True}])
def test_google_revoke_failure_does_not_stop_the_disconnect(
    sites: Sites, fakes: FakeProviders, breakage: dict[str, object]
) -> None:
    manager = sites.staff(MANAGE)
    connect(manager, fakes, "gina", provider="google")
    fakes.tamper.update(breakage)
    line = the_line()
    assert disconnect_post(manager, line.pk).status_code == 200
    assert the_line().status == "disconnected"
    assert the_line().refresh_token == ""
    (event,) = AuditEvent.objects.filter(action="mailbox.disconnected")
    assert event.meta["revoked"] is False


def test_a_line_that_needs_reconnect_can_be_disconnected(
    sites: Sites, fakes: FakeProviders
) -> None:
    manager = sites.staff(MANAGE)
    connect(manager, fakes)
    invalidate(sites, the_line())
    assert disconnect_post(manager, the_line().pk).status_code == 200
    assert the_line().status == "disconnected"


def test_disconnect_is_refused_for_the_wrong_caller_or_line(
    sites: Sites, fakes: FakeProviders
) -> None:
    manager = sites.staff(MANAGE)
    connect(manager, fakes)
    line = the_line()
    before = secrets_of(line)
    assert disconnect_post(sites.staff("mailbox.read", name="ro"), line.pk).status_code == 403
    assert disconnect_post(Client(), line.pk).status_code == 401
    strict = Client(enforce_csrf_checks=True)
    strict.force_login(User.objects.get(username="kim_hanbit"))
    assert disconnect_post(strict, line.pk).status_code == 403
    other = sites.staff(MANAGE, tenant=sites.dasom)
    assert disconnect_post(other, line.pk, DASOM).status_code == 404
    assert disconnect_post(manager, "01HNOSUCHLINE").status_code == 404
    assert (the_line().status, secrets_of(the_line())) == ("connected", before)
    assert disconnect_post(manager, line.pk).status_code == 200
    again = disconnect_post(manager, line.pk)  # 이미 끊었다
    assert (again.status_code, again.json()["error"]) == (409, "illegal_transition")


def test_disconnect_service_is_tenant_scoped(sites: Sites, fakes: FakeProviders) -> None:
    connect(sites.staff(MANAGE), fakes)
    with with_tenant(sites.dasom), pytest.raises(NotFound):
        disconnect(_admin(), the_line().pk)
    assert the_line().status == "connected"


def test_no_secret_reaches_audit_logs_or_outbox_on_reconnect_and_disconnect(
    sites: Sites, fakes: FakeProviders, clock: FixedClock, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("DEBUG")
    manager = sites.staff(MANAGE)
    connect(manager, fakes, "gina", provider="google")
    url = authorize_url(reconnect_start(manager, the_line().pk))
    callback(manager, fakes.authorize(url, account="gina"))
    seen_before = secrets_of(the_line())
    disconnect_post(manager, the_line().pk)
    audit = json.dumps(list(AuditEvent.objects.values_list("meta", "changes")), default=str)
    outbox = json.dumps(list(Outbox.objects.values_list("payload", flat=True)), default=str)
    for secret in (*seen_before, GOOGLE_CLIENT_SECRET, *fakes.access, *fakes.refresh):
        assert all(secret not in text for text in (audit, outbox, caplog.text)), secret


# --- 관리 명령 ---


def run(*args: str) -> str:
    out = StringIO()
    call_command("kit_mailbox", *args, stdout=out)
    return out.getvalue()


def test_status_lists_the_tenants_lines_without_tokens(sites: Sites, fakes: FakeProviders) -> None:
    connect(sites.staff(MANAGE), fakes)
    connect(sites.staff(MANAGE, tenant=sites.dasom), fakes, "gina", DASOM, "google")
    line = MailConnection._base_manager.get(tenant=sites.hanbit)
    invalidate(sites, line)
    shown = run("status", "--tenant", "hanbit")
    assert shown.split() == [
        line.pk,
        "microsoft",
        "adele.vance@example.com",
        "needs_reconnect",
        "invalid_grant",
    ]
    assert "gina" not in shown  # 다른 테넌트 줄은 안 보인다
    assert not any(token in shown for token in secrets_of(line))


def test_disconnect_command_ends_the_line_of_that_tenant_only(
    sites: Sites, fakes: FakeProviders
) -> None:
    connect(sites.staff(MANAGE), fakes)
    line = the_line()
    with pytest.raises(CommandError, match="not_found"):
        run("disconnect", line.pk, "--tenant", "dasom")
    assert the_line().status == "connected"
    assert run("disconnect", line.pk, "--tenant", "hanbit").split() == [line.pk, "disconnected"]
    assert the_line().refresh_token == ""
    with pytest.raises(CommandError, match="illegal_transition"):
        run("disconnect", line.pk, "--tenant", "hanbit")


def test_command_needs_a_known_tenant_in_multi_mode(sites: Sites) -> None:
    with pytest.raises(CommandError, match="--tenant"):
        run("status")
    with pytest.raises(CommandError, match="없는 테넌트"):
        run("status", "--tenant", "nowhere")
