"""데모 시나리오 — 원장이 가짜 Microsoft·Google 메일함을 연결하고 메일을 내보낸다.

연결 시작(`mailbox.manage`) → 가짜 동의 화면에서 계정 고르기 → 콜백이 연결 줄을 만든다(토큰은 봉인,
주소는 Microsoft `/me` 의 `mail`·Google ID 토큰의 `email`) → 같은 줄로 `sendMail`·Gmail `send` 가
가짜 공급자에 MIME 그대로 닿는다. 다른 학원이 같은 계정을 잇거나 관리자 동의가 필요하면 거절된다.
"""

from __future__ import annotations

import urllib.parse
from datetime import timedelta
from typing import Any

import pytest
from django.db import connection
from django.test import Client

from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.mailbox import testing
from sandcorp_kit.mailbox.models import MailConnection
from sandcorp_kit.mailbox.outbound import use_network
from sandcorp_kit.mailbox.service import ack_delta, delta, list_folders, send_mime
from sandcorp_kit.mailbox.testing import Account, FakeProviders
from tests.people import login, member

pytestmark = pytest.mark.django_db

RETURN_URL = "https://demo.example.com/settings/mailbox"


def landed(location: str) -> dict[str, str]:
    """돌아온 `RETURN_URL` 의 질의(`mailbox`·`reason`·`intent`·`connection`…)."""
    parts = urllib.parse.urlsplit(location)
    assert f"{parts.scheme}://{parts.netloc}{parts.path}" == RETURN_URL
    return dict(urllib.parse.parse_qsl(parts.query))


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
    fakes = FakeProviders(testing.RECORDED, {"adele": ADELE})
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
        assert landed(wrong["Location"]) == {"mailbox": "error", "reason": "state_mismatch"}
        assert not MailConnection.unscoped(reason="시험 확인").exists()

        done = director.get("/kit/mailbox/oauth/callback/", query)
        assert done.status_code == 302
        assert landed(done["Location"])["mailbox"] == "connected"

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
    fakes = FakeProviders(testing.RECORDED, {"gina": gina, "adele": ADELE})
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
        assert landed(joined)["mailbox"] == "connected"
        taken = run(rival, "dasom", "google", "gina")
        assert landed(taken) == {
            "mailbox": "error",
            "reason": "account_taken",
            "intent": "connect",
        }  # 다른 학원이 잇고 있는 줄의 id 는 싣지 않는다
        assert landed(joined)["connection"] not in taken
        consent = run(rival, "dasom", "microsoft", "adele", "65001")
        assert landed(consent)["reason"] == "admin_consent_required"
        assert landed(consent)["consent_url"].startswith("https://login")

        with with_tenant(hanbit):
            row = MailConnection.objects.get()
            assert (row.provider, row.address) == ("google", "gina.lee@example.com")
            assert send_mime(row, MIME) == "17f0c5a3b2d4e6f8"
        assert not MailConnection.unscoped(reason="시험 확인").filter(tenant=dasom).exists()

    (sent,) = fakes.sent
    assert (sent.mime, sent.provider, sent.account) == (MIME, "google", gina)


def test_consent_is_revoked_then_the_director_reconnects_and_finally_disconnects() -> None:
    """관리자가 공급자에서 동의를 거두면 다음 갱신이 `needs_reconnect` 로 막고, 같은 계정으로만
    다시 이어 붙는다. 끊은 줄은 일하지 않고, 다른 학원은 이 줄을 건드릴 수 없다."""
    from sandcorp_kit.core.errors import NotPermitted

    hanbit = Tenant.objects.create(slug="hanbit", name="한빛 수학학원")
    dasom = Tenant.objects.create(slug="dasom", name="다솜 영어학원")
    bob = Account("a1b2c3d4-0000-4000-8000-000000000002", "bob.kim@example.com")
    fakes = FakeProviders(testing.RECORDED, {"adele": ADELE, "bob": bob})
    director, rival = login(member(hanbit, "director", "admin")), login(member(dasom, "d", "admin"))
    here = {"X-Tenant": "hanbit"}
    clock = FixedClock()

    def post(client: Client, path: str, tenant: str = "hanbit") -> Any:
        return client.post(path, content_type="application/json", headers={"X-Tenant": tenant})

    def reconnect(account: str) -> str:
        with with_tenant(hanbit):
            line_id = MailConnection.objects.get().pk
        started = post(director, f"/kit/mailbox/{line_id}/reconnect/")
        assert started.status_code == 200
        query = fakes.authorize(started.json()["authorize_url"], account=account)
        return str(director.get("/kit/mailbox/oauth/callback/", query)["Location"])

    with use_clock(clock), use_network(fakes.network):
        started = director.post(
            "/kit/mailbox/connect/",
            {"provider": "microsoft"},
            content_type="application/json",
            headers=here,
        )
        query = fakes.authorize(started.json()["authorize_url"], account="adele")
        assert landed(director.get("/kit/mailbox/oauth/callback/", query)["Location"]) == {
            "mailbox": "connected",
            "intent": "connect",
            "connection": str(MailConnection.unscoped(reason="시험 확인").get().pk),
        }
        with with_tenant(hanbit):
            line = MailConnection.objects.get()

        # 동의를 거두면 다음 갱신이 거절 → needs_reconnect, 이후 공급자 호출 없음
        fakes.revoke("adele")
        clock.advance(3600)
        with with_tenant(hanbit):
            with pytest.raises(NotPermitted) as stopped:
                send_mime(MailConnection.objects.get(), MIME)
            assert stopped.value.code == "mailbox_reconnect_needed"
            row = MailConnection.objects.get()
            assert (row.status, row.reason) == ("needs_reconnect", "invalid_grant")
        calls = len(fakes.calls)
        with with_tenant(hanbit), pytest.raises(NotPermitted):
            send_mime(MailConnection.objects.get(), MIME)
        assert len(fakes.calls) == calls

        # 다른 계정으로는 이을 수 없고, 같은 계정이면 줄이 되살아난다
        assert landed(reconnect("bob"))["reason"] == "account_mismatch"
        with with_tenant(hanbit):
            assert MailConnection.objects.get().status == "needs_reconnect"
        assert landed(reconnect("adele"))["mailbox"] == "connected"
        with with_tenant(hanbit):
            row = MailConnection.objects.get()
            assert (row.pk, row.status, row.reason) == (line.pk, "connected", "")
            assert send_mime(row, MIME) is None

        # 다른 학원은 이 줄을 이어 붙이지도 끊지도 못한다
        assert post(rival, f"/kit/mailbox/{line.pk}/reconnect/", "dasom").status_code == 404
        assert post(rival, f"/kit/mailbox/{line.pk}/disconnect/", "dasom").status_code == 404

        gone = post(director, f"/kit/mailbox/{line.pk}/disconnect/")
        assert gone.json() == {"id": line.pk, "status": "disconnected"}
        with with_tenant(hanbit):
            row = MailConnection.objects.get()
            assert (row.status, row.refresh_token, row.live_account_key) == (
                "disconnected",
                "",
                None,
            )
            with pytest.raises(NotPermitted) as closed:
                send_mime(row, MIME)
            assert closed.value.code == "mailbox_disconnected"
    assert len(fakes.sent) == 1


def test_director_adds_the_read_scope_then_polls_the_inbox_without_losing_mail() -> None:
    """보내기만 연결한 메일함에 읽기 범위를 늘리면 폴더 목록·새 메일 머리를 받는다. 앱이 처리하기
    전에 죽으면 같은 메일이 다시 오고, 8일 끊긴 뒤에는 7일치만 메워 `truncated` 로 알린다. Gmail
    줄은 못 읽는다."""
    from sandcorp_kit.core.errors import FeatureUnavailable

    hanbit = Tenant.objects.create(slug="hanbit", name="한빛 수학학원")
    gina = Account("110169484474386276334", "gina.lee@example.com")
    fakes = FakeProviders(testing.RECORDED, {"adele": ADELE, "gina": gina})
    director = login(member(hanbit, "director", "admin"))
    clock = FixedClock()
    inbox = "AAMkAGI2TG93AAA="

    def post(path: str) -> Any:
        return director.post(path, content_type="application/json", headers={"X-Tenant": "hanbit"})

    def connect(provider: str, account: str) -> str:
        started = director.post(
            "/kit/mailbox/connect/",
            {"provider": provider},
            content_type="application/json",
            headers={"X-Tenant": "hanbit"},
        )
        director.get(
            "/kit/mailbox/oauth/callback/",
            fakes.authorize(started.json()["authorize_url"], account=account),
        )
        with with_tenant(hanbit):
            return MailConnection.objects.get(provider=provider).pk

    with use_clock(clock), use_network(fakes.network):
        line_id = connect("microsoft", "adele")
        gmail_id = connect("google", "gina")
        started = clock.at
        with with_tenant(hanbit):
            row = MailConnection.objects.get(pk=line_id)
            with pytest.raises(FeatureUnavailable) as no_read:  # 보내기만 연결 — 아직 못 읽는다
                list_folders(row)
            assert no_read.value.code == "mailbox_no_read"

        # 늘리기 — 다른 계정은 거절, 같은 계정이면 상태 그대로 Mail.Read 가 붙는다
        extend = post(f"/kit/mailbox/{line_id}/extend/")
        wrong = fakes.authorize(extend.json()["authorize_url"], account="gina")
        mismatch = landed(director.get("/kit/mailbox/oauth/callback/", wrong)["Location"])
        assert (mismatch["reason"], mismatch["intent"]) == ("account_mismatch", "extend")
        extend = post(f"/kit/mailbox/{line_id}/extend/")
        right = fakes.authorize(extend.json()["authorize_url"], account="adele")
        assert (
            landed(director.get("/kit/mailbox/oauth/callback/", right)["Location"])["mailbox"]
            == "connected"
        )
        assert (
            post(f"/kit/mailbox/{gmail_id}/extend/").status_code == 400
        )  # Gmail 줄은 늘릴 수 없다

        fakes.put_folder("adele", inbox, "Inbox")
        with with_tenant(hanbit):
            row = MailConnection.objects.get(pk=line_id)
            assert (row.status, "Mail.Read" in row.scopes) == ("connected", True)
            assert [folder.name for folder in list_folders(row)] == ["Inbox"]

            fakes.put_mail("adele", inbox, message_id="<r1@example.com>", received_at=started)
            first = delta(row, inbox, since=started)
            assert [head.message_id for head in first.items] == ["<r1@example.com>"]
            again = delta(row, inbox, since=started)  # ack 전에 죽었다 — 같은 메일이 다시 온다
            assert [head.message_id for head in again.items] == ["<r1@example.com>"]
            ack_delta(row, inbox, again.cursor)
            assert delta(row, inbox).items == ()

            # 8일 끊긴 뒤 시작점이 만료 — 7일치만 메우고 알린다
            clock.advance(8 * 86400)
            fakes.expire_delta("adele", inbox)
            fakes.put_mail(
                "adele",
                inbox,
                message_id="<r2@example.com>",
                received_at=started + timedelta(days=2),
            )
            page = delta(row, inbox)
            assert ([head.message_id for head in page.items], page.truncated) == (
                ["<r2@example.com>"],
                True,
            )

            gmail = MailConnection.objects.get(pk=gmail_id)
            with pytest.raises(FeatureUnavailable) as google:
                delta(gmail, "INBOX")
            assert google.value.code == "mailbox_no_read"


def test_director_replies_loses_the_answer_then_finds_the_sent_mail_and_a_bounce() -> None:
    """원장이 받은 문의에 Graph 로 답장한다. 보낸 뒤 응답이 끊기면 효과 미상 — 보낸편지함을 찾아
    보냈는지 판정하고, 배달 실패 보고(DSN)에서 원 메일 머리를 뽑는다."""
    from sandcorp_kit.core.errors import NeedsHuman
    from sandcorp_kit.mailbox.service import find_dsn, find_sent

    hanbit = Tenant.objects.create(slug="hanbit", name="한빛 수학학원")
    fakes = FakeProviders(testing.RECORDED, {"adele": ADELE})
    director = login(member(hanbit, "director", "admin"))
    clock = FixedClock()
    inbox = "AAMkAGI2TG93AAA="
    reply = MIME.replace(b"Message-ID: <a1@", b"In-Reply-To: <q1@example.com>\r\nMessage-ID: <a1@")
    with use_clock(clock), use_network(fakes.network):
        started = director.post(
            "/kit/mailbox/connect/",
            {"provider": "microsoft"},
            content_type="application/json",
            headers={"X-Tenant": "hanbit"},
        )
        director.get(
            "/kit/mailbox/oauth/callback/",
            fakes.authorize(started.json()["authorize_url"], account="adele"),
        )
        with with_tenant(hanbit):
            line = MailConnection.objects.get()
            extended = director.post(
                f"/kit/mailbox/{line.pk}/extend/",
                content_type="application/json",
                headers={"X-Tenant": "hanbit"},
            )
        director.get(
            "/kit/mailbox/oauth/callback/",
            fakes.authorize(extended.json()["authorize_url"], account="adele"),
        )
        fakes.put_folder("adele", inbox, "Inbox")
        question = fakes.put_mail(
            "adele", inbox, message_id="<q1@example.com>", received_at=clock.at, in_reply_to=None
        )
        window = (clock.at - timedelta(hours=1), clock.at + timedelta(hours=1))
        with with_tenant(hanbit):
            line = MailConnection.objects.get()
            assert find_sent(line, to="kim@example.com", window=window) == []
            fakes.tamper["send_reply_lost"] = True
            with pytest.raises(NeedsHuman) as unknown:
                send_mime(line, reply, reply_to=question)
            assert unknown.value.code == "mailbox_send_unknown"
            (found,) = find_sent(
                line, to="kim@example.com", in_reply_to="<q1@example.com>", window=window
            )
            assert found.message_id == "<a1@example.com>"

            fakes.put_dsn(
                "adele", inbox, received_at=clock.at, original_message_id="<a1@example.com>"
            )
            (bounce,) = find_dsn(line, clock.at - timedelta(hours=1))
            assert (bounce.original_message_id, bounce.original_in_reply_to) == (
                "<a1@example.com>",
                "<a1@example.com>",
            )
    assert len(fakes.sent) == 1
