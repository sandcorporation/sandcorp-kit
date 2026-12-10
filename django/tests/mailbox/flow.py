"""연결 흐름 도우미 — 시작 → 가짜 공급자 → 콜백."""

from __future__ import annotations

import urllib.parse
from collections.abc import Mapping
from typing import TYPE_CHECKING

from django.test import Client

from sandcorp_kit.mailbox.testing import Account, FakeProviders
from tests.vectors import VECTORS

RECORDED = VECTORS / "mailbox" / "recorded"
HANBIT = {"X-Tenant": "hanbit"}
DASOM = {"X-Tenant": "dasom"}
CONNECT = "/kit/mailbox/connect/"
CALLBACK = "/kit/mailbox/oauth/callback/"
RETURN_URL = "https://demo.example.com/settings/mailbox"

ADELE = Account(
    "87d349ed-44d7-43e1-9a83-5f2406dee5bd",
    "adele.vance@example.com",
    "adele.vance@example.onmicrosoft.com",
)
# `mail` 이 비어 있는 계정 — 주소는 `userPrincipalName` 이다.
BOB = Account("5e1c0a52-0000-4000-8000-000000000002", "", "bob@example.onmicrosoft.com")

# Google 계정 — `sub` 가 account_id, `email` 이 주소.
GINA = Account("110169484474386276334", "gina.lee@example.com")
HANA = Account("110169484474386276999", "hana.park@example.com")

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse as Response


def outcome(location: str) -> dict[str, str]:
    """콜백이 돌려보낸 `RETURN_URL` 의 질의."""
    return dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(location).query))


def landing(location: str) -> str:
    """`intent`·`connection` 을 뺀 돌아오는 주소 — 이유·끝 모양만 견주는 시험이 쓴다."""
    parts = urllib.parse.urlsplit(location)
    kept = [
        (key, value)
        for key, value in urllib.parse.parse_qsl(parts.query)
        if key not in ("intent", "connection")
    ]
    return urllib.parse.urlunsplit(parts._replace(query=urllib.parse.urlencode(kept)))


def start(client: Client, headers: Mapping[str, str] = HANBIT, provider: str = "microsoft") -> str:
    answer = client.post(
        CONNECT, {"provider": provider}, content_type="application/json", headers=headers
    )
    assert answer.status_code == 200, answer.content
    url: str = answer.json()["authorize_url"]
    return url


def reconnect_start(client: Client, line_id: str, headers: Mapping[str, str] = HANBIT) -> Response:
    return client.post(
        f"/kit/mailbox/{line_id}/reconnect/", content_type="application/json", headers=headers
    )


def extend_start(client: Client, line_id: str, headers: Mapping[str, str] = HANBIT) -> Response:
    return client.post(
        f"/kit/mailbox/{line_id}/extend/", content_type="application/json", headers=headers
    )


def disconnect_post(client: Client, line_id: str, headers: Mapping[str, str] = HANBIT) -> Response:
    return client.post(
        f"/kit/mailbox/{line_id}/disconnect/", content_type="application/json", headers=headers
    )


def callback(client: Client, query: Mapping[str, str]) -> Response:
    return client.get(CALLBACK, dict(query))


def connect(
    client: Client,
    fakes: FakeProviders,
    account: str = "adele",
    headers: Mapping[str, str] = HANBIT,
    provider: str = "microsoft",
) -> Response:
    """한 번에 끝까지 — 시작 → 계정 고르기 → 콜백."""
    return callback(client, fakes.authorize(start(client, headers, provider), account=account))
