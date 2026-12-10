"""검토 환경 한 바퀴(design.md §7 15) — 진짜 `http` 어댑터가 `ENDPOINTS` 로 가짜 서버에 붙고,
`fake-*` 명령이 같은 서버를 부린다. 관리자가 연결하고 보내고, 같은 계정을 다른 학원이 잇지 못하고,
토큰 철회로 `needs_reconnect`, 다른 계정은 거부·같은 계정은 복귀, 범위를 늘려 받기, 끊긴 기간 메움,
끊기까지. 동시 갱신 경합은 `tests/mailbox/test_mailbox_race.py`(PG).
"""

from __future__ import annotations

import urllib.parse
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta
from io import StringIO
from typing import Any

import pytest
from django.conf import settings
from django.core.management import call_command
from django.db import connection
from django.test import Client, override_settings

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import NotPermitted
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.outbound.testing import FakeNetwork
from sandcorp_kit.core.outbound.wire import RawReply, Request
from sandcorp_kit.mailbox import testing
from sandcorp_kit.mailbox.fake_server import INBOX_ID, FakeServer
from sandcorp_kit.mailbox.models import MailConnection
from sandcorp_kit.mailbox.outbound import use_network
from sandcorp_kit.mailbox.service import send_mime
from tests.people import login, member

pytestmark = pytest.mark.django_db

BASE = "http://fake-review.example:8811"
CALLBACK = "/kit/mailbox/oauth/callback/"
MIME = b"From: adele.vance@example.com\r\nTo: kim@example.com\r\nSubject: a\r\n\r\nb\r\n"


class ServerNetwork(FakeNetwork):
    """연결기를 가짜 서버로 바꾼 `FakeNetwork` — 소켓 없이 서버가 모든 요청을 받는다."""

    def __init__(self, server: FakeServer) -> None:
        super().__init__(dns={"fake-review.example": ["10.0.0.5"]})
        self.server = server

    def connect(self, request: Request) -> RawReply:
        self.calls.append(request)
        headers = {"Host": f"{request.host}:{request.port}", **dict(request.headers)}
        answer = self.server.handle(request.method, request.target, headers, request.body)
        headers = {name.lower(): value for name, value in answer.headers.items()}
        return RawReply(answer.status, headers, answer.body)


@contextmanager
def review_environment(server: FakeServer) -> Iterator[None]:
    """운영 코드 경로 그대로: `http` 어댑터 + `ENDPOINTS`(서버 주소) + `OUTBOUND["ALLOW"]`."""
    base: dict[str, Any] = dict(settings.SANDCORP_KIT)
    mailbox = {
        **base["MAILBOX"],
        "ENDPOINTS": {
            name: f"{BASE}/{name}"
            for name in ("google_authorize", "google_oauth", "gmail", "ms_login", "graph")
        },
    }
    options = {
        "MICROSOFT_CLIENT_ID": testing.CLIENT_ID,
        "MICROSOFT_CLIENT_SECRET": testing.CLIENT_SECRET,
        "GOOGLE_CLIENT_ID": testing.GOOGLE_CLIENT_ID,
        "GOOGLE_CLIENT_SECRET": testing.GOOGLE_CLIENT_SECRET,
    }
    kit = {
        **base,
        "MAILBOX": mailbox,
        "OUTBOUND": {"ALLOW": [BASE]},
        "SLOTS": {**base.get("SLOTS", {}), "mailbox.provider": "http"},
        "ADAPTERS": {
            **base.get("ADAPTERS", {}),
            "mailbox.provider": {"http": {"default": {"ID": "review", "OPTIONS": options}}},
        },
    }
    with override_settings(SANDCORP_KIT=kit), use_network(ServerNetwork(server).network):
        yield


def consent(server: FakeServer, authorize_url: str, account: str, choice: str = "allow") -> str:
    """동의 화면(가짜 서버)에서 하나 고르면 돌아가는 콜백 주소(경로+질의)."""
    parts = urllib.parse.urlsplit(authorize_url)
    assert parts.geturl().startswith(f"{BASE}/ms_login/")  # ENDPOINTS 가 주소를 돌렸다
    path = parts.path.removeprefix("/ms_login")
    page = server.handle("GET", f"/ms_login{path}?{parts.query}", {}, b"")
    assert page.status == 200 and b"<form" in page.body
    form = urllib.parse.urlencode({"q": parts.query, "account": account, "choice": choice})
    done = server.handle("POST", f"/ms_login{path}", {}, form.encode())
    assert done.status == 302
    location = urllib.parse.urlsplit(done.headers["Location"])
    assert location.path == CALLBACK
    return f"{location.path}?{location.query}"


def run(*args: str) -> str:
    out = StringIO()
    call_command("kit_mailbox", *args, stdout=out)
    return out.getvalue()


def test_review_environment_round_from_connect_to_disconnect() -> None:
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛 수학학원")
    dasom = Tenant.objects.create(slug="dasom", name="다솜 영어학원")
    director = login(member(hanbit, "director", "admin"))
    rival = login(member(dasom, "rival", "admin"))
    server = FakeServer(testing.RECORDED)
    clock = FixedClock()

    def post(client: Client, path: str, tenant: str = "hanbit") -> Any:
        body = {"provider": "microsoft"} if path.endswith("/connect/") else {}
        return client.post(
            path, body, content_type="application/json", headers={"X-Tenant": tenant}
        )

    def link(client: Client, account: str, tenant: str = "hanbit", path: str = "connect/") -> str:
        started = post(client, f"/kit/mailbox/{path}", tenant)
        assert started.status_code == 200, started.content
        callback = consent(server, started.json()["authorize_url"], account)
        return str(client.get(callback)["Location"])

    def landed(location: str) -> dict[str, str]:
        return dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(location).query))

    with use_clock(clock), review_environment(server):
        # 1. 연결 — 토큰은 암호문, 주소는 /me 에서
        joined = landed(link(director, "adele"))
        assert (joined["mailbox"], joined["intent"]) == ("connected", "connect")
        with with_tenant(hanbit):
            line = MailConnection.objects.get()
            assert (line.provider, line.address) == ("microsoft", "adele.vance@example.com")
            assert joined["connection"] == str(line.pk)
            access, refresh = line.access_token, line.refresh_token
        with connection.cursor() as cursor:
            cursor.execute("SELECT access_token, refresh_token FROM kit_mailbox_mailconnection")
            (stored,) = cursor.fetchall()
        assert access not in "".join(stored) and refresh not in "".join(stored)

        # 2. 보내기 한 통이 가짜 Graph 에 도착
        with with_tenant(hanbit):
            assert send_mime(MailConnection.objects.get(), MIME) is None
        (sent,) = server.fakes.sent
        assert sent.mime == MIME

        # 3. 같은 계정을 다른 학원이 잇지 못한다 · 취소·범위 일부·관리자 동의 길
        where = link(rival, "adele", "dasom")
        refused = landed(where)
        assert (refused["reason"], refused["intent"]) == ("account_taken", "connect")
        assert (
            "connection" not in refused and str(line.pk) not in where
        )  # 남의 연결 id 는 안 나간다
        denied = consent(
            server, post(rival, "/kit/mailbox/connect/", "dasom").json()["authorize_url"],
            "taken", "deny",
        )  # fmt: skip
        assert "reason=cancelled" in str(rival.get(denied)["Location"])
        partial = consent(
            server, post(rival, "/kit/mailbox/connect/", "dasom").json()["authorize_url"],
            "taken", "partial",
        )  # fmt: skip
        assert "reason=scope_missing" in str(rival.get(partial)["Location"])
        wanted = consent(
            server, post(rival, "/kit/mailbox/connect/", "dasom").json()["authorize_url"],
            "taken", "admin_consent",
        )  # fmt: skip
        assert "reason=admin_consent_required" in str(rival.get(wanted)["Location"])
        assert not MailConnection.unscoped(reason="시험 확인").filter(tenant=dasom).exists()

        # 4. 토큰 철회(`fake-revoke`) → 다음 갱신이 거절 → needs_reconnect, 이후 호출 거부
        assert run("fake-revoke", "adele", "--server", BASE) == "revoked adele\n"
        clock.advance(3600)
        with with_tenant(hanbit):
            with pytest.raises(NotPermitted) as stopped:
                send_mime(MailConnection.objects.get(), MIME)
            assert stopped.value.code == "mailbox_reconnect_needed"
            row = MailConnection.objects.get()
            assert (row.status, row.reason) == ("needs_reconnect", "invalid_grant")
        assert AuditEvent.objects.filter(action="mailbox.invalidated").count() == 1
        refreshes = server.fakes.token_calls
        with with_tenant(hanbit), pytest.raises(NotPermitted):
            send_mime(MailConnection.objects.get(), MIME)
        assert server.fakes.token_calls == refreshes  # 이후 공급자 호출 없음

        # 5. 다른 계정으로 다시 연결은 거부, 같은 계정이면 복귀
        assert landed(link(director, "taken", path=f"{line.pk}/reconnect/")) == {
            "mailbox": "error",
            "reason": "account_mismatch",
            "intent": "reconnect",
            "connection": str(line.pk),
        }
        assert landed(link(director, "adele", path=f"{line.pk}/reconnect/")) == {
            "mailbox": "connected",
            "intent": "reconnect",
            "connection": str(line.pk),
        }
        with with_tenant(hanbit):
            row = MailConnection.objects.get()
            assert (row.pk, row.status, row.reason) == (line.pk, "connected", "")

        # 6. 범위 늘리기 → 메일을 넣고(`fake-put`) 받기(`poll`) → 끊긴 기간 메움(`fake-gap`)
        assert landed(link(director, "adele", path=f"{line.pk}/extend/")) == {
            "mailbox": "connected",
            "intent": "extend",
            "connection": str(line.pk),
        }
        run(  # 폴더가 서버에 생기고, 시작 전의 메일은 받지 않는다
            "fake-put", "adele", "--server", BASE, "--message-id", "<base@example.com>",
            "--at", (clock.at - timedelta(minutes=1)).isoformat(),
        )  # fmt: skip
        assert run("poll", line.pk, INBOX_ID, "--tenant", "hanbit") == "0 items truncated=false\n"
        clock.advance(10)
        put = run(
            "fake-put", "adele", "--server", BASE, "--message-id", "<q1@example.com>",
            "--at", clock.at.isoformat(),
        )  # fmt: skip
        assert put.startswith("put ")
        first = run("poll", line.pk, INBOX_ID, "--tenant", "hanbit", "--ack").splitlines()
        assert first[-2:] == ["1 items truncated=false", "acked"]
        assert "<q1@example.com>" in first[0]
        run("fake-put", "adele", "--server", BASE, "--message-id", "<old@example.com>",
            "--at", (clock.at - timedelta(days=9)).isoformat())  # fmt: skip
        assert run("fake-gap", "--days", "8", "--tenant", "hanbit", "--server", BASE) == (
            "gap 8 days: 1 connections\n"
        )
        refill = run("poll", line.pk, INBOX_ID, "--tenant", "hanbit").splitlines()
        # 7일치만 메우고 알린다 — 9일 전 메일은 받을 수 없다
        assert refill[-1] == "2 items truncated=true"
        assert not any("<old@example.com>" in line for line in refill)
        assert (
            sum("<base@example.com>" in line or "<q1@example.com>" in line for line in refill) == 2
        )

        # 7. 끊기 — 토큰은 지워지고 다른 학원은 건드릴 수 없다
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
