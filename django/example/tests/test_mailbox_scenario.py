"""데모 시나리오 — 원장이 가짜 Microsoft·Google 메일함을 연결하고 메일을 내보낸다.

연결 시작(`mailbox.manage`) → 가짜 동의 화면에서 계정 고르기 → 콜백이 연결 줄을 만든다(토큰은 봉인,
주소는 Microsoft `/me` 의 `mail`·Google ID 토큰의 `email`) → 같은 줄로 `sendMail`·Gmail `send` 가
가짜 공급자에 MIME 그대로 닿는다. 다른 학원이 같은 계정을 잇거나 관리자 동의가 필요하면 거절된다.
"""

from __future__ import annotations

import urllib.parse

import pytest
from django.db import connection
from django.test import Client

from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.mailbox.models import MailConnection
from sandcorp_kit.mailbox.outbound import use_network
from sandcorp_kit.mailbox.service import send_mime
from sandcorp_kit.mailbox.testing import Account, FakeProviders
from tests.people import login, member
from tests.vectors import VECTORS

pytestmark = pytest.mark.django_db

RETURN_URL = "https://demo.example.com/settings/mailbox"
ADELE = Account(
    "87d349ed-44d7-43e1-9a83-5f2406dee5bd",
    "adele.vance@example.com",
    "adele.vance@example.onmicrosoft.com",
)
MIME = (
    b"From: adele.vance@example.com\r\nTo: kim@example.com\r\nSubject: =?utf-8?b?7JWI64WV?=\r\n"
    b"Message-ID: <a1@example.com>\r\nMIME-Version: 1.0\r\n"
    b"Content-Type: text/plain; charset=utf-8\r\n"
    b"\r\n\xec\x95\x88\xeb\x85\x95\xed\x95\x98\xec\x84\xb8\xec\x9a\x94\r\n.\r\n"
)


def test_director_connects_a_fake_microsoft_mailbox_and_sends_one_mail() -> None:
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛 수학학원")
    director = login(member(hanbit, "director", "admin"))
    fakes = FakeProviders(VECTORS / "mailbox" / "recorded", {"adele": ADELE})
    with use_clock(FixedClock()), use_network(fakes.network):
        started = director.post(
            "/kit/mailbox/connect/",
            {"provider": "microsoft"},
            content_type="application/json",
            headers={"X-Tenant": "hanbit"},
        )
        assert started.status_code == 200
        query = fakes.authorize(started.json()["authorize_url"], account="adele")

        wrong = director.get("/kit/mailbox/oauth/callback/", {**query, "state": "x.y"})
        assert wrong.status_code == 302
        assert (
            urllib.parse.urlsplit(wrong["Location"]).query == "mailbox=error&reason=state_mismatch"
        )
        assert not MailConnection.unscoped(reason="시험 확인").exists()

        done = director.get("/kit/mailbox/oauth/callback/", query)
        assert (done.status_code, done["Location"]) == (302, RETURN_URL + "?mailbox=connected")

        with with_tenant(hanbit):
            row = MailConnection.objects.get()
            assert (row.provider, row.address, row.status) == (
                "microsoft",
                "adele.vance@example.com",
                "connected",
            )
            access, refresh = row.access_token, row.refresh_token
            assert send_mime(row, MIME) is None
        with connection.cursor() as cursor:
            cursor.execute("SELECT access_token, refresh_token FROM kit_mailbox_mailconnection")
            (stored,) = cursor.fetchall()
        assert access not in "".join(stored)
        assert refresh not in "".join(stored)

    (sent,) = fakes.sent
    assert (sent.mime, sent.account) == (MIME, ADELE)


def test_director_connects_a_fake_google_mailbox_and_the_account_stays_unique() -> None:
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛 수학학원")
    dasom = Tenant.objects.create(slug="dasom", name="다솜 영어학원")
    gina = Account("110169484474386276334", "gina.lee@example.com")
    fakes = FakeProviders(VECTORS / "mailbox" / "recorded", {"gina": gina, "adele": ADELE})
    director, rival = login(member(hanbit, "director", "admin")), login(member(dasom, "d", "admin"))

    def run(
        client: Client, tenant: str, provider: str, account: str, consent: str | None = None
    ) -> str:
        started = client.post(
            "/kit/mailbox/connect/",
            {"provider": provider},
            content_type="application/json",
            headers={"X-Tenant": tenant},
        )
        url = started.json()["authorize_url"]
        query = fakes.authorize(url, account=account, admin_consent=consent)
        return str(client.get("/kit/mailbox/oauth/callback/", query)["Location"])

    with use_clock(FixedClock()), use_network(fakes.network):
        joined = run(director, "hanbit", "google", "gina")
        assert joined == RETURN_URL + "?mailbox=connected"
        taken = run(rival, "dasom", "google", "gina")
        assert taken == RETURN_URL + "?mailbox=error&reason=account_taken"
        consent = run(rival, "dasom", "microsoft", "adele", "65001")
        assert "reason=admin_consent_required&consent_url=https%3A%2F%2Flogin" in consent

        with with_tenant(hanbit):
            row = MailConnection.objects.get()
            assert (row.provider, row.address) == ("google", "gina.lee@example.com")
            assert send_mime(row, MIME) == "17f0c5a3b2d4e6f8"
        assert not MailConnection.unscoped(reason="시험 확인").filter(tenant=dasom).exists()

    (sent,) = fakes.sent
    assert (sent.mime, sent.provider, sent.account) == (MIME, "google", gina)
