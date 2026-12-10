"""범위 늘리기(`POST <id>/extend/` + 콜백 ⑤ 의 extend 길) — `Mail.Read` 를 더한다
(spec/modules/mailbox.md 「OAuth」).

입구 표 칸: 「콜백(reconnect·extend)」 열(테넌트 일치·state 결속·같은 계정·토큰 봉인·스코프)."""

from __future__ import annotations

import urllib.parse

import pytest
from django.contrib.auth.models import User
from django.db import connection
from django.test import Client

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.core.clock import FixedClock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Outbox
from sandcorp_kit.core.ops import system_principal
from sandcorp_kit.mailbox.models import MailConnection, MailConnectState
from sandcorp_kit.mailbox.service import disconnect, ensure_access
from sandcorp_kit.mailbox.states import CONNECTIONS
from sandcorp_kit.mailbox.testing import FakeProviders
from tests.mailbox.conftest import Sites
from tests.mailbox.flow import (
    DASOM,
    RETURN_URL,
    callback,
    connect,
    extend_start,
    landing,
)

pytestmark = pytest.mark.django_db

MANAGE = "mailbox.manage"
CONNECTED = f"{RETURN_URL}?mailbox=connected"


def failed(reason: str) -> str:
    return f"{RETURN_URL}?mailbox=error&reason={reason}"


def the_line() -> MailConnection:
    return MailConnection._base_manager.get()


def authorize_url(answer: object) -> str:
    assert answer.status_code == 200, answer.content  # type: ignore[attr-defined]
    url: str = answer.json()["authorize_url"]  # type: ignore[attr-defined]
    return url


# --- 늘리기 시작 ---


def test_start_extend_binds_state_to_the_line_and_asks_for_mail_read(
    sites: Sites, fakes: FakeProviders
) -> None:
    manager = sites.staff(MANAGE)
    connect(manager, fakes)
    line = the_line()
    url = authorize_url(extend_start(manager, line.pk))
    query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
    assert query["scope"] == "offline_access " + " ".join([*line.scopes, "Mail.Read"])
    nonce, _, signature = query["state"].partition(".")
    assert signature
    row = MailConnectState.objects.get(nonce=nonce)
    assert (row.intent, row.connection_id, row.tenant_id) == ("extend", line.pk, sites.hanbit.pk)
    assert (row.provider, row.used_at) == ("microsoft", None)


def test_start_extend_is_refused_for_the_wrong_caller_or_line(
    sites: Sites, fakes: FakeProviders
) -> None:
    manager = sites.staff(MANAGE)
    connect(manager, fakes)
    line = the_line()
    assert extend_start(sites.staff("mailbox.read", name="ro"), line.pk).status_code == 403
    assert extend_start(Client(), line.pk).status_code == 401
    strict = Client(enforce_csrf_checks=True)
    strict.force_login(User.objects.get(username="kim_hanbit"))
    assert extend_start(strict, line.pk).status_code == 403
    other = sites.staff(MANAGE, tenant=sites.dasom)  # 다른 테넌트·없는 줄은 있는지도 알리지 않는다
    assert extend_start(other, line.pk, DASOM).status_code == 404
    assert extend_start(manager, "01HNOSUCHLINE").status_code == 404
    assert not MailConnectState.objects.filter(intent="extend").exists()


def test_start_extend_of_a_google_or_disconnected_line_is_not_allowed(
    sites: Sites, fakes: FakeProviders
) -> None:
    manager = sites.staff(MANAGE)
    connect(manager, fakes, "gina", provider="google")
    answer = extend_start(manager, the_line().pk)
    assert (answer.status_code, answer.json()["error"]) == (400, "mailbox_not_allowed")
    connect(manager, fakes, "adele")
    line = MailConnection._base_manager.get(provider="microsoft")
    with with_tenant(sites.hanbit):
        disconnect(system_principal("cli:test", "cli"), line.pk)
    answer = extend_start(manager, line.pk)
    assert (answer.status_code, answer.json()["error"]) == (400, "mailbox_not_allowed")
    assert not MailConnectState.objects.filter(intent="extend").exists()


# --- 콜백 ⑤ extend ---


def extend(
    manager: Client, fakes: FakeProviders, line: MailConnection, account: str = "adele"
) -> str:
    """시작 → 계정 고르기 → 콜백 — 돌아갈 주소."""
    url = authorize_url(extend_start(manager, line.pk))
    return str(landing(callback(manager, fakes.authorize(url, account=account))["Location"]))


def test_same_account_gets_mail_read_and_the_state_stays_as_it_was(
    sites: Sites, fakes: FakeProviders, clock: FixedClock
) -> None:
    manager = sites.staff(MANAGE)
    connect(manager, fakes)
    old = the_line()
    clock.advance(1000)
    assert extend(manager, fakes, old) == CONNECTED
    line = the_line()
    assert line.pk == old.pk
    assert (line.status, line.live_account_key) == ("connected", old.live_account_key)
    assert line.scopes == [*old.scopes, "Mail.Read"]
    assert (line.access_token, line.refresh_token) != (old.access_token, old.refresh_token)
    assert MailConnection._base_manager.count() == 1
    (audit,) = AuditEvent.objects.filter(action="mailbox.scope_extended")
    assert audit.target_id == old.pk
    assert audit.meta["added"] == ["Mail.Read"]
    assert not AuditEvent.objects.filter(action="mailbox.reconnected").exists()
    with connection.cursor() as cursor:  # 봉인해서 쓴다
        cursor.execute("SELECT access_token, refresh_token FROM kit_mailbox_mailconnection")
        stored = "".join(cursor.fetchone())
    assert line.access_token not in stored
    assert line.refresh_token not in stored
    assert line.access_token not in str(audit.meta)
    assert not Outbox.objects.exists()


def test_extend_of_a_needs_reconnect_line_brings_it_back(
    sites: Sites, fakes: FakeProviders
) -> None:
    manager = sites.staff(MANAGE)
    connect(manager, fakes)
    old = the_line()
    with with_tenant(sites.hanbit):
        CONNECTIONS.transition_or_raise(
            MailConnection.objects, old.pk, "mark_invalid", reason="invalid_grant"
        )
    # 다른 계정이면 거부 — 줄은 needs_reconnect 그대로
    assert extend(manager, fakes, old, account="bob") == failed("account_mismatch")
    still = the_line()
    assert (still.status, still.reason) == ("needs_reconnect", "invalid_grant")
    assert still.scopes == old.scopes
    # 같은 계정이면 reconnect 간선으로 connected 로 돌아온다
    assert extend(manager, fakes, old) == CONNECTED
    line = the_line()
    assert (line.status, line.reason, line.reason_at) == ("connected", "", None)
    assert "Mail.Read" in line.scopes
    assert line.live_account_key == old.live_account_key


def test_another_account_is_refused_and_nothing_is_written(
    sites: Sites, fakes: FakeProviders
) -> None:
    manager = sites.staff(MANAGE)
    connect(manager, fakes)
    before = the_line()
    assert extend(manager, fakes, before, account="bob") == failed("account_mismatch")
    line = the_line()
    assert line.scopes == before.scopes
    assert (line.access_token, line.refresh_token) == (before.access_token, before.refresh_token)
    assert (line.status, line.access_expires_at) == (before.status, before.access_expires_at)
    assert not AuditEvent.objects.filter(action="mailbox.scope_extended").exists()


def test_a_grant_without_mail_read_is_refused_as_scope_missing(
    sites: Sites, fakes: FakeProviders
) -> None:
    manager = sites.staff(MANAGE)
    connect(manager, fakes)
    before = the_line()
    fakes.tamper["token_scope"] = (
        "https://graph.microsoft.com/Mail.Send https://graph.microsoft.com/User.Read openid"
    )
    assert extend(manager, fakes, before) == failed("scope_missing")
    line = the_line()  # 토큰을 버린다
    assert (line.scopes, line.access_token) == (before.scopes, before.access_token)


def test_extend_state_is_bound_once_to_session_person_and_a_live_line(
    sites: Sites, fakes: FakeProviders
) -> None:
    manager = sites.staff(MANAGE)
    connect(manager, fakes)
    line = the_line()
    url = authorize_url(extend_start(manager, line.pk))
    query = fakes.authorize(url, account="adele")
    other_session = sites.staff(MANAGE, name="lee")  # 다른 사람·다른 세션
    assert landing(callback(other_session, query)["Location"]) == failed("state_mismatch")
    assert the_line().scopes == line.scopes  # 틀린 시도도 state 를 쓴다(1회)
    assert landing(callback(manager, query)["Location"]) == failed("state_mismatch")
    # 시작 뒤 콜백 전에 줄이 끊기면 토큰을 쓰지 않는다.
    url = authorize_url(extend_start(manager, line.pk))
    query = fakes.authorize(url, account="adele")
    with with_tenant(sites.hanbit):
        disconnect(system_principal("cli:test", "cli"), line.pk)
    assert landing(callback(manager, query)["Location"]) == failed("state_mismatch")
    done = the_line()
    assert (done.status, done.scopes, done.refresh_token) == ("disconnected", line.scopes, "")


def test_extended_line_keeps_working_after_a_refresh(
    sites: Sites, fakes: FakeProviders, clock: FixedClock
) -> None:
    manager = sites.staff(MANAGE)
    connect(manager, fakes)
    assert extend(manager, fakes, the_line()) == CONNECTED
    clock.advance(3600)
    with with_tenant(sites.hanbit):  # 갱신해도 Mail.Read 가 남는다(줄 scopes 를 다시 보낸다)
        assert ensure_access(MailConnection.objects.get())
    assert "Mail.Read" in the_line().scopes
    assert fakes.token_calls == 3
