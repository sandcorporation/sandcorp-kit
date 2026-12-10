"""접근 토큰 갖추기·보내기(`ensure_access`·`send_mime`) — spec/modules/mailbox.md 「토큰 갱신」.

입구 표 칸: 「ensure_access」(문맥 줄)·「보내기·조회」(문맥 줄, 토큰·공급자 오류 본문 없음)."""

from __future__ import annotations

import urllib.parse
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta
from typing import Any

import pytest
from django.conf import settings
from django.test import override_settings

from sandcorp_kit.core.clock import FixedClock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import (
    KitConfigError,
    NeedsHuman,
    NotFound,
    NotPermitted,
    Rejected,
    Transient,
)
from sandcorp_kit.mailbox import conf
from sandcorp_kit.mailbox.models import MailConnection
from sandcorp_kit.mailbox.providers import FakeProvider
from sandcorp_kit.mailbox.service import ensure_access, send_mime
from sandcorp_kit.mailbox.states import CONNECTIONS
from sandcorp_kit.mailbox.testing import FakeProviders
from tests.mailbox.conftest import Sites
from tests.mailbox.flow import connect

pytestmark = pytest.mark.django_db

MIME = (
    b"From: adele.vance@example.com\r\nTo: kim@example.com\r\nSubject: =?utf-8?b?7JWI64WV?=\r\n"
    b"Message-ID: <a1@example.com>\r\nMIME-Version: 1.0\r\n"
    b"Content-Type: text/plain; charset=utf-8\r\n"
    b"\r\n\xec\x95\x88\xeb\x85\x95\xed\x95\x98\xec\x84\xb8\xec\x9a\x94\r\n.\r\n"
)


@pytest.fixture
def mailbox(sites: Sites, fakes: FakeProviders) -> MailConnection:
    connect(sites.staff("mailbox.manage"), fakes)
    with with_tenant(sites.hanbit):
        return MailConnection.objects.get()


def forms(fakes: FakeProviders) -> list[dict[str, str]]:
    return [
        dict(urllib.parse.parse_qsl(call.body.decode()))
        for call in fakes.calls
        if call.target.endswith("/token")
    ]


def test_valid_access_token_is_reused_without_a_call(
    sites: Sites, fakes: FakeProviders, mailbox: MailConnection
) -> None:
    before = len(fakes.calls)
    with with_tenant(sites.hanbit):
        assert ensure_access(mailbox) == mailbox.access_token
    assert len(fakes.calls) == before


def test_expired_access_token_is_refreshed_and_the_new_refresh_token_is_kept(
    sites: Sites, fakes: FakeProviders, clock: FixedClock, mailbox: MailConnection
) -> None:
    old = (mailbox.access_token, mailbox.refresh_token)
    clock.advance(3599 - 59)  # 만료 60초 전 안쪽
    with with_tenant(sites.hanbit):
        token = ensure_access(mailbox)
        saved = MailConnection.objects.get()
    assert token != old[0]
    assert (saved.access_token, saved.refresh_token) != old
    assert saved.access_token == token
    assert saved.access_expires_at == clock.at + timedelta(seconds=3599)
    refresh = forms(fakes)[-1]
    assert (refresh["grant_type"], refresh["refresh_token"]) == ("refresh_token", old[1])
    assert refresh["scope"] == "openid User.Read Mail.Send"


def test_send_mime_arrives_verbatim_as_plain_text_to_graph(
    sites: Sites, fakes: FakeProviders, mailbox: MailConnection
) -> None:
    with with_tenant(sites.hanbit):
        assert send_mime(mailbox, MIME) is None  # Graph 는 보낸 메일 id 를 주지 않는다
    (sent,) = fakes.sent
    assert sent.mime == MIME
    assert sent.content_type == "text/plain"
    assert sent.account.account_id == mailbox.account_id
    assert fakes.net.headers_of(-1)["authorization"] == f"Bearer {mailbox.access_token}"


@pytest.mark.parametrize("status", [429, 503])
def test_busy_provider_is_transient(
    sites: Sites, fakes: FakeProviders, mailbox: MailConnection, status: int
) -> None:
    fakes.tamper["send_status"] = status
    with with_tenant(sites.hanbit), pytest.raises(Transient) as caught:
        send_mime(mailbox, MIME)
    assert caught.value.code == "mailbox_unavailable"
    assert fakes.sent == []


def test_other_provider_refusal_is_rejected_without_the_response_body(
    sites: Sites, fakes: FakeProviders, mailbox: MailConnection
) -> None:
    fakes.tamper["send_status"] = 400
    with with_tenant(sites.hanbit), pytest.raises(Rejected) as caught:
        send_mime(mailbox, MIME)
    assert caught.value.code == "mailbox_bad_request"
    assert "Access is denied" not in str(caught.value)


def test_send_cut_off_after_the_request_is_unknown(
    sites: Sites, fakes: FakeProviders, mailbox: MailConnection
) -> None:
    fakes.tamper["send_fail"] = True
    with with_tenant(sites.hanbit), pytest.raises(NeedsHuman) as caught:
        send_mime(mailbox, MIME)
    assert caught.value.code == "mailbox_send_unknown"


def test_connection_that_needs_reconnect_makes_no_provider_call(
    sites: Sites, fakes: FakeProviders, mailbox: MailConnection
) -> None:
    before = len(fakes.calls)
    with with_tenant(sites.hanbit):
        CONNECTIONS.transition_or_raise(
            MailConnection.objects, mailbox.pk, "mark_invalid", reason="invalid_grant"
        )
        mailbox.refresh_from_db()
        with pytest.raises(NotPermitted) as caught:
            send_mime(mailbox, MIME)
    assert caught.value.code == "mailbox_reconnect_needed"
    assert len(fakes.calls) == before


def test_other_tenants_connection_is_not_found(
    sites: Sites, fakes: FakeProviders, mailbox: MailConnection
) -> None:
    before = len(fakes.calls)
    with with_tenant(sites.dasom), pytest.raises(NotFound):
        send_mime(mailbox, MIME)
    assert len(fakes.calls) == before


@contextmanager
def production(monkeypatch: pytest.MonkeyPatch, **mailbox: object) -> Iterator[None]:
    """`DEBUG`·`DEMO_MODE`·`ALLOW_FAKE` 가 모두 꺼진 운영처럼 — 암호화 키 등은 시험 값 그대로 두고
    「검토 환경 허용」만 끈다(`ENDPOINTS` 규칙이 보는 것은 그것뿐이다)."""
    base: dict[str, Any] = dict(settings.SANDCORP_KIT)
    base["MAILBOX"] = {**base.get("MAILBOX", {}), **mailbox}
    monkeypatch.setattr(conf, "fake_allowed", lambda: False)
    with override_settings(SANDCORP_KIT=base):
        yield


def test_production_with_endpoints_equal_to_the_defaults_still_refreshes_and_sends(
    sites: Sites,
    fakes: FakeProviders,
    clock: FixedClock,
    mailbox: MailConnection,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    same = {name: f"{url}/" for name, url in FakeProvider.endpoints.items()}  # 끝 `/` 도 같은 값
    clock.advance(3600)
    with production(monkeypatch, ENDPOINTS=same), with_tenant(sites.hanbit):
        assert ensure_access(mailbox)  # 갱신
        assert send_mime(mailbox, MIME) is None  # 보내기
    assert len(fakes.sent) == 1


def test_production_refuses_endpoints_that_differ_from_the_defaults_on_refresh_and_send(
    sites: Sites,
    fakes: FakeProviders,
    clock: FixedClock,
    mailbox: MailConnection,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = len(fakes.calls)
    moved = {**FakeProvider.endpoints, "ms_login": "https://elsewhere.example"}
    clock.advance(3600)  # 만료 — 갱신이 로그인 주소로 나간다
    with (
        production(monkeypatch, ENDPOINTS=moved),
        with_tenant(sites.hanbit),
        pytest.raises(KitConfigError),
    ):
        ensure_access(mailbox)
    other = {**FakeProvider.endpoints, "graph": "https://elsewhere.example"}
    with production(monkeypatch, ENDPOINTS=other), with_tenant(sites.hanbit):
        fresh = ensure_access(MailConnection.objects.get())  # 기본 로그인 주소라 갱신은 된다
        with pytest.raises(KitConfigError):
            send_mime(mailbox, MIME)  # 보내기는 graph 주소를 바꿨다
    assert fresh
    assert (
        [call.target for call in fakes.calls[calls:]]
        == [  # 막힌 호출은 공급자로 나가지 않았다
            call.target for call in fakes.calls[calls:] if "/token" in call.target
        ]
    )
