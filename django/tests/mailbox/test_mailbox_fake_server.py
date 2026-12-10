"""가짜 서버(`fake-server`)의 authorize 다섯 길·제어 끝점, 그리고 `fake-*` 명령.

서버는 소켓 없이 `FakeServer.handle` 로 부르고, 명령은 `Control` 의 관문 전송기를 `FakeNetwork`
위에서 서버로 이어 돌린다. 소켓을 실제로 여는 시험은 마지막 하나뿐이다.
"""

from __future__ import annotations

import json
import threading
import urllib.parse
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta
from io import StringIO
from typing import Any, cast

import pytest
from django.conf import settings
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import override_settings

from sandcorp_kit.core.outbound import Network
from sandcorp_kit.core.outbound.testing import FakeNetwork, FakeReply
from sandcorp_kit.core.outbound.wire import Request
from sandcorp_kit.mailbox import fake_server
from sandcorp_kit.mailbox.fake_server import (
    CONTROL,
    GOOGLE_AUTHORIZE,
    MS_ADMIN_CONSENT,
    MS_AUTHORIZE,
    Answer,
    FakeServer,
)
from sandcorp_kit.mailbox.outbound import use_network
from sandcorp_kit.mailbox.service import delta
from tests.mailbox.conftest import INBOX, Mailbox
from tests.mailbox.flow import RECORDED

BASE = "http://fake-review.example:8811"
REDIRECT = "https://demo.example.com/kit/mailbox/oauth/callback/"
CLIENT = "00000000-0000-0000-0000-000000000001"  # 가짜 서버가 정한 시험 값(testing.CLIENT_ID)


def _server() -> FakeServer:
    return FakeServer(RECORDED)


def _query(path: str, **extra: str) -> str:
    from sandcorp_kit.mailbox import testing

    query = {
        "client_id": testing.GOOGLE_CLIENT_ID if path == GOOGLE_AUTHORIZE else testing.CLIENT_ID,
        "response_type": "code",
        "redirect_uri": REDIRECT,
        "scope": "openid offline_access User.Read Mail.Send",
        "state": "n.sig",
        **extra,
    }
    if path == GOOGLE_AUTHORIZE:
        query.update(
            access_type="offline",
            prompt="consent",
            scope="openid email https://www.googleapis.com/auth/gmail.send",
        )
    return urllib.parse.urlencode(query)


def _choose(
    server: FakeServer, path: str, account: str, choice: str, **extra: str
) -> dict[str, str]:
    """동의 화면에서 하나 골랐을 때 돌아가는 콜백 질의."""
    form = urllib.parse.urlencode(
        {"q": _query(path, **extra), "account": account, "choice": choice}
    )
    answer = server.handle(
        "POST", path, {"Content-Type": "application/x-www-form-urlencoded"}, form.encode()
    )
    assert answer.status == 302, answer.body
    location = urllib.parse.urlsplit(answer.headers["Location"])
    assert f"{location.scheme}://{location.netloc}{location.path}" == REDIRECT
    return dict(urllib.parse.parse_qsl(location.query))


def _json(answer: Answer) -> Any:
    assert answer.status == 200, answer.body
    return json.loads(answer.body)


# --- authorize 다섯 길 ---


def test_the_consent_page_lists_only_the_providers_accounts_and_the_choices() -> None:
    server = _server()
    page = server.handle("GET", f"{MS_AUTHORIZE}?{_query(MS_AUTHORIZE)}", {}, b"").body.decode()
    assert 'value="adele"' in page and 'value="taken"' in page and 'value="gina"' not in page
    assert all(
        f"value={choice}" in page for choice in ("allow", "deny", "partial", "admin_consent")
    )
    google = server.handle("GET", f"{GOOGLE_AUTHORIZE}?{_query(GOOGLE_AUTHORIZE)}", {}, b"")
    assert b'value="gina"' in google.body and b"value=admin_consent" not in google.body


def test_the_consent_page_refuses_a_missing_or_foreign_redirect() -> None:
    server = _server()
    bare = f"{MS_AUTHORIZE}?client_id=x"
    assert server.handle("GET", bare, {}, b"").status == 400
    bad = urllib.parse.urlencode({"q": _query(MS_AUTHORIZE, redirect_uri="javascript:1")})
    assert server.handle("POST", MS_AUTHORIZE, {}, f"{bad}&choice=allow&account=adele".encode())


def test_allow_gives_a_code_with_the_full_scope() -> None:
    server = _server()
    found = _choose(server, MS_AUTHORIZE, "adele", "allow")
    assert found["state"] == "n.sig"
    assert "Mail.Send" in server.fakes.codes[found["code"]].scope


def test_deny_comes_back_as_access_denied() -> None:
    found = _choose(_server(), MS_AUTHORIZE, "adele", "deny")
    assert found["error"] == "access_denied" and "code" not in found


def test_partial_gives_a_code_without_the_send_scope() -> None:
    server = _server()
    found = _choose(server, MS_AUTHORIZE, "adele", "partial")
    scope = server.fakes.codes[found["code"]].scope
    assert "Mail.Send" not in scope and "User.Read" in scope
    google = _choose(server, GOOGLE_AUTHORIZE, "gina", "partial")
    assert "gmail.send" not in server.fakes.codes[google["code"]].scope


def test_admin_consent_comes_back_as_aadsts65001() -> None:
    found = _choose(_server(), MS_AUTHORIZE, "adele", "admin_consent")
    assert found["error"] == "access_denied"
    assert found["error_description"].startswith("AADSTS65001")


def test_the_admin_consent_page_answers_with_admin_consent_true() -> None:
    server = _server()
    query = urllib.parse.urlencode({"redirect_uri": REDIRECT, "client_id": CLIENT})
    assert b"<form" in server.handle("GET", f"{MS_ADMIN_CONSENT}?{query}", {}, b"").body
    done = server.handle(
        "POST", MS_ADMIN_CONSENT, {}, urllib.parse.urlencode({"q": query}).encode()
    )
    assert done.status == 302 and "admin_consent=True" in done.headers["Location"]


def test_the_taken_account_is_an_ordinary_microsoft_account_of_the_server() -> None:
    server = _server()
    found = _choose(server, MS_AUTHORIZE, "taken", "allow")
    grant = server.fakes.codes[found["code"]]
    assert grant.account == fake_server.TAKEN  # 앱이 다른 테넌트에 이미 연결해 둔 계정


def test_an_unknown_account_or_choice_is_a_plain_400() -> None:
    server = _server()
    for account, choice in (("nobody", "allow"), ("adele", "maybe")):
        form = urllib.parse.urlencode(
            {"q": _query(MS_AUTHORIZE), "account": account, "choice": choice}
        )
        assert server.handle("POST", MS_AUTHORIZE, {}, form.encode()).status == 400


# --- 제어 끝점 ---


def _control(server: FakeServer, method: str, path: str, **body: object) -> Answer:
    return server.handle(method, f"/{CONTROL}{path}", {}, json.dumps(body).encode())


def test_put_then_show_lists_the_mail_the_head_and_the_thread() -> None:
    server = _server()
    made = _json(
        _control(
            server,
            "POST",
            "/put",
            account="adele",
            message_id="<a1@example.com>",
            at="2026-01-02T03:04:05+00:00",
            sender="who@example.com",
            conversation_id="CONV1",
        )
    )["id"]
    shown = _json(_control(server, "GET", "/show"))["accounts"]
    heads = shown["adele"]["folders"][fake_server.INBOX_ID]["threads"]["CONV1"]
    assert [(head["id"], head["message_id"]) for head in heads] == [(made, "<a1@example.com>")]
    assert shown["adele"]["refreshable"] is False  # 아직 토큰을 받은 적이 없다
    assert "body" not in heads[0]  # 머리만


def test_put_sent_and_dsn_land_in_the_sent_box_and_the_inbox() -> None:
    server = _server()
    _control(server, "POST", "/put", account="adele", kind="sent", to=["kim@example.com"])
    _control(server, "POST", "/put", account="adele", kind="dsn", to=["nobody@example.net"])
    shown = _json(_control(server, "GET", "/show"))["accounts"]["adele"]
    assert len(shown["sent"]) == 1
    assert sum(len(t) for f in shown["folders"].values() for t in f["threads"].values()) == 1


@pytest.mark.parametrize(
    "body",
    [
        {"account": "adele", "kind": "nope"},
        {"account": "adele", "at": "2026-01-02T03:04:05"},  # 시간대 없음
        {"account": "adele", "at": "not a date"},
    ],
)
def test_put_refuses_bad_input_with_a_400(body: dict[str, object]) -> None:
    assert _control(_server(), "POST", "/put", **body).status == 400


def test_the_control_names_unknown_accounts_and_routes() -> None:
    server = _server()
    assert _control(server, "POST", "/put", account="nobody").status == 404
    assert _control(server, "POST", "/revoke", account="").status == 404
    assert _control(server, "POST", "/nope").status == 404
    assert _control(server, "DELETE", "/show").status == 405
    assert server.handle("POST", f"/{CONTROL}/put", {}, b"{not json").status == 400


def test_an_account_can_be_named_by_its_address() -> None:
    server = _server()
    made = _control(server, "POST", "/put", account="adele.vance@example.com")
    assert made.status == 200


def test_revoke_makes_the_account_unrefreshable_and_expire_names_its_folders() -> None:
    server = _server()
    server.fakes.refresh["r1"] = fake_server.ADELE
    shown = _json(_control(server, "GET", "/show"))["accounts"]["adele"]
    assert shown["refreshable"] is True
    _control(server, "POST", "/revoke", account="adele")
    assert _json(_control(server, "GET", "/show"))["accounts"]["adele"]["refreshable"] is False
    _control(server, "POST", "/put", account="adele")
    assert _json(_control(server, "POST", "/expire", account="adele"))["folders"] == [
        fake_server.INBOX_ID
    ]


def test_timeout_drops_the_next_send_after_the_request_arrived() -> None:
    server = _server()
    _control(server, "POST", "/timeout")
    assert server.fakes.tamper["send_fail"] is True


def test_other_paths_are_404_and_the_proxy_answers_unknown_hosts_with_404() -> None:
    server = _server()
    assert server.handle("GET", "/elsewhere", {}, b"").status == 404
    assert server.handle("GET", "/graph/nope/never", {}, b"").status == 404


def test_the_control_client_needs_a_review_environment(settings: Any) -> None:
    from sandcorp_kit.core.errors import KitConfigError

    kit = {**settings.SANDCORP_KIT, "TESTING": False}
    with override_settings(SANDCORP_KIT=kit), pytest.raises(KitConfigError):
        fake_server.Control(BASE)


# --- 명령: 제어 끝점을 서버로 잇는다 ---


def _network(server: FakeServer) -> Network:
    net = FakeNetwork(dns={"fake-review.example": ["10.0.0.5"]})

    def handler(request: Request) -> FakeReply:
        answer = server.handle(request.method, request.target, dict(request.headers), request.body)
        if answer.status == 0:
            return FakeReply(fail="body", reason="timeout")
        return FakeReply(answer.status, answer.headers, answer.body)

    for name in ("show", "put", "revoke", "expire", "timeout"):
        net.route(f"{BASE}/{CONTROL}/{name}", handler)
    return net.network


@contextmanager
def review(server: FakeServer) -> Iterator[None]:
    kit = {**settings.SANDCORP_KIT, "OUTBOUND": {"ALLOW": [BASE]}}
    with override_settings(SANDCORP_KIT=kit), use_network(_network(server)):
        yield


def run(*args: str) -> str:
    out = StringIO()
    call_command("kit_mailbox", *args, stdout=out)
    return out.getvalue()


def test_fake_put_and_fake_show_print_one_line_per_mail() -> None:
    server = _server()
    with review(server):
        put = run(
            "fake-put", "adele", "--server", BASE, "--message-id", "<c1@example.com>",
            "--at", "2026-01-02T03:04:05+00:00", "--conversation", "CONV9",
        )  # fmt: skip
        shown = run("fake-show", "--server", BASE).splitlines()
    mail_id = put.split()[1]
    assert put.startswith("put ")
    assert "adele microsoft adele.vance@example.com no-refresh-token" in shown
    assert (
        f"  {fake_server.INBOX_ID} CONV9 {mail_id} <c1@example.com> 2026-01-02T03:04:05Z"
    ) in "\n".join(shown)


def test_fake_put_header_adds_the_headers_in_order_and_the_sender_name() -> None:
    server = _server()
    with review(server):
        put = run(
            "fake-put", "adele", "--server", BASE, "--message-id", "<c2@example.com>",
            "--sender-name", "김고객", "--header", "Auto-Submitted: auto-replied",
            "--header", "Delivered-To:inquiry@example.com", "--header", "X-Loop-Reply: 1",
        )  # fmt: skip
    (row,) = [
        cast(dict[str, Any], mail)
        for folder in server.fakes.folders[server.fakes.accounts["adele"]].values()
        for mail in folder.mails
        if mail["id"] == put.split()[1]
    ]
    assert [(h["name"], h["value"]) for h in row["internetMessageHeaders"]][1:] == [
        ("Auto-Submitted", "auto-replied"),
        ("Delivered-To", "inquiry@example.com"),
        ("X-Loop-Reply", "1"),
    ]
    assert row["from"]["emailAddress"]["name"] == "김고객"


def test_a_header_option_without_a_colon_is_a_command_error() -> None:
    with review(_server()), pytest.raises(CommandError, match="이름:값"):
        run("fake-put", "adele", "--server", BASE, "--header", "Auto-Submitted")


def test_fake_revoke_and_fake_timeout_reach_the_server() -> None:
    server = _server()
    with review(server):
        assert run("fake-revoke", "adele", "--server", BASE) == "revoked adele\n"
        assert run("fake-timeout", "--server", BASE) == "timeout armed\n"
    assert server.fakes.tamper["send_fail"] is True


def test_a_bad_answer_from_the_server_is_a_command_error_without_a_secret() -> None:
    with review(_server()), pytest.raises(CommandError, match="404"):
        run("fake-put", "nobody", "--server", BASE)


def test_the_fake_commands_are_refused_outside_a_review_environment() -> None:
    kit = {**settings.SANDCORP_KIT, "TESTING": False}
    with override_settings(SANDCORP_KIT=kit):
        for args in (("fake-show",), ("fake-timeout",), ("fake-server",)):
            with pytest.raises(CommandError, match="검토 환경"):
                run(*args)


def test_fake_gap_pulls_the_start_points_back_and_the_next_poll_refills(box: Mailbox) -> None:
    box.fakes.tamper.clear()
    start = box.clock.at
    box.clock.advance(10)
    delta(box.line(), INBOX)
    first = run("poll", box.line_id, INBOX, "--tenant", "hanbit", "--ack")
    assert "acked" in first
    server = _server()
    server.fakes = box.fakes  # 같은 가짜 공급자를 서버가 들고 있다
    server.kinds = {"adele": ("microsoft", "")}
    box.mail("lost", start - timedelta(days=9))
    with review(server):
        out = run("fake-gap", "--days", "8", "--tenant", "hanbit", "--server", BASE)
    assert out == "gap 8 days: 1 connections\n"
    page = run("poll", box.line_id, INBOX, "--tenant", "hanbit").splitlines()
    assert page[-1] == "0 items truncated=true"  # 7일보다 오래된 메일은 받을 수 없다


def test_fake_gap_refuses_a_non_positive_number_of_days(sites: Any) -> None:
    with pytest.raises(CommandError, match="양의 정수"):
        run("fake-gap", "--days", "0", "--tenant", "hanbit")


def test_fake_gap_needs_a_known_tenant(sites: Any) -> None:
    with pytest.raises(CommandError, match="없는 테넌트"):
        run("fake-gap", "--days", "2", "--tenant", "nope")


# --- 소켓 한 번 ---


def _raw(port: int, request: bytes) -> bytes:
    import socket

    with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
        sock.sendall(request)
        chunks = []
        while chunk := sock.recv(65536):
            chunks.append(chunk)
    return b"".join(chunks)


def test_the_real_socket_server_answers_and_drops_the_connection_on_a_timeout() -> None:
    server = _server()
    httpd = fake_server.serve(server, "127.0.0.1", 0)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        port = httpd.server_address[1]
        shown = _raw(port, f"GET /{CONTROL}/show HTTP/1.0\r\nHost: x\r\n\r\n".encode())
        head, _, body = shown.partition(b"\r\n\r\n")
        assert head.startswith(b"HTTP/1.0 200") and b'"adele"' in body
        # 상태 0 응답(요청을 받은 뒤 응답 없이 끊는다)은 소켓에 아무것도 쓰지 않고 닫는다
        server.handle = lambda *a, **k: Answer(0, {}, b"")  # type: ignore[method-assign]
        assert _raw(port, b"GET /x HTTP/1.0\r\nHost: x\r\n\r\n") == b""
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(2)
