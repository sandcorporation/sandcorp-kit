"""`FakeProviders` — core `FakeNetwork` 위의 가짜 공급자(Microsoft 로그인·Graph). 실네트워크 없음.

    fakes = FakeProviders(RECORDED, accounts={"adele": Account("87d3…", "adele@example.com")})
    with use_network(fakes.network):
        query = fakes.authorize(authorize_url, account="adele")   # → 콜백 질의 `{code, state}`

응답 모양은 녹화 고정본(`spec/vectors/mailbox/recorded/microsoft/`)이고, 값만 호출마다 채운다.
`tamper` 는 다음 응답 하나를 바꾼다: `token_scope`(허락 범위 문자열), `token_error`(상태),
`me_status`, `send_status`, `network_down`(연결 실패), `send_fail`(요청을 보낸 뒤 끊김).
"""

from __future__ import annotations

import base64
import json
import urllib.parse
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from sandcorp_kit.core import ids
from sandcorp_kit.core.outbound import Network
from sandcorp_kit.core.outbound.testing import FakeNetwork, FakeReply, Handler
from sandcorp_kit.core.outbound.wire import Request
from sandcorp_kit.mailbox.providers import FakeProvider

FAKE_PUBLIC_IP = "93.184.215.14"
CLIENT_ID = "00000000-0000-0000-0000-000000000001"
CLIENT_SECRET = "fake-client-secret"


@dataclass(frozen=True, slots=True)
class Account:
    """가짜 Microsoft 계정 — `/me` 의 `id`·`mail`(비면 `userPrincipalName`)."""

    account_id: str
    mail: str = ""
    upn: str = ""


@dataclass(slots=True)
class _Grant:
    account: Account
    scope: str


@dataclass(slots=True)
class SentMail:
    """가짜 Graph 가 받은 `sendMail` 한 번 — 본문(Base64 를 푼 MIME)과 요청 머리."""

    mime: bytes
    content_type: str
    account: Account


def _reply(status: int, body: object) -> FakeReply:
    return FakeReply(status, {"Content-Type": "application/json"}, json.dumps(body).encode())


def _serve(net: FakeNetwork, url: str, handler: Handler) -> None:
    net.add_host(urllib.parse.urlsplit(url).hostname or "", [FAKE_PUBLIC_IP])
    net.route(url, handler)


class FakeProviders:
    def __init__(
        self,
        recorded: Path,
        accounts: Mapping[str, Account],
        *,
        net: FakeNetwork | None = None,
    ) -> None:
        self.net = net or FakeNetwork()
        self.accounts = dict(accounts)
        folder = recorded / "microsoft"
        self.recorded: dict[str, dict[str, object]] = {
            name: cast(dict[str, object], json.loads((folder / f"{name}.json").read_text()))
            for name in ("token", "me", "token-invalid-grant", "send-error")
        }
        self.codes: dict[str, _Grant] = {}
        self.access: dict[str, Account] = {}
        self.refresh: dict[str, Account] = {}
        self.sent: list[SentMail] = []
        self.tamper: dict[str, object] = {}
        endpoints = FakeProvider.endpoints
        login, graph = endpoints["ms_login"], endpoints["graph"]
        _serve(self.net, f"{login}/organizations/oauth2/v2.0/token", self._token_handler)
        _serve(self.net, f"{graph}/v1.0/me", self._me_handler)
        _serve(self.net, f"{graph}/v1.0/me/sendMail", self._send_handler)

    @property
    def network(self) -> Network:
        """`use_network(fakes.network)` 로 꽂는다."""
        return self.net.network

    @property
    def calls(self) -> list[Request]:
        return self.net.calls

    # ── 사람 쪽(브라우저) ──

    def authorize(self, url: str, *, account: str, deny: bool = False) -> dict[str, str]:
        """authorize 주소를 받아 콜백 질의(`code`·`state` 또는 `error`)를 돌려준다."""
        query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
        state = query.get("state", "")
        if query.get("client_id") != CLIENT_ID or query.get("response_type") != "code":
            return {"error": "invalid_request", "state": state}
        if deny:
            return {
                "error": "access_denied",
                "error_description": "AADSTS65004: The user declined to consent.",
                "state": state,
            }
        code = ids.token_urlsafe(16)
        self.codes[code] = _Grant(self.accounts[account], query.get("scope", ""))
        return {"code": code, "state": state}

    def revoke(self, account: str) -> None:
        """이 계정에 내준 갱신 토큰을 모두 거둔다(다음 갱신은 `invalid_grant`)."""
        target = self.accounts[account]
        self.refresh = {token: who for token, who in self.refresh.items() if who != target}

    # ── 공급자 쪽 ──

    def _down(self) -> bool:
        return bool(self.tamper.pop("network_down", False))

    def _mint(self, account: Account, scope: str | None) -> dict[str, object]:
        body = dict(self.recorded["token"])
        access, refresh = ids.token_urlsafe(18), ids.token_urlsafe(18)
        self.access[access] = account
        self.refresh[refresh] = account
        body["access_token"] = access
        body["refresh_token"] = refresh
        body["id_token"] = ids.token_urlsafe(18)
        override = self.tamper.pop("token_scope", None)
        if isinstance(override, str):
            body["scope"] = override
        elif scope is not None:
            body["scope"] = scope
        return body

    def _token_handler(self, request: Request) -> FakeReply:
        if self._down():
            return FakeReply(fail="connect")
        if request.method != "POST":
            return _reply(405, {"error": "method_not_allowed"})
        form = dict(urllib.parse.parse_qsl(request.body.decode()))
        failed = self.tamper.pop("token_error", None)
        if isinstance(failed, int):
            invalid = self.recorded["token-invalid-grant"]
            return _reply(failed, invalid if failed == 400 else {"error": "server_error"})
        if form.get("client_id") != CLIENT_ID or form.get("client_secret") != CLIENT_SECRET:
            return _reply(401, {"error": "invalid_client"})
        if form.get("grant_type") == "authorization_code":
            grant = self.codes.pop(form.get("code", ""), None)
            if grant is None:
                return _reply(400, self.recorded["token-invalid-grant"])
            return _reply(200, self._mint(grant.account, _expand(grant.scope) or None))
        who = self.refresh.pop(form.get("refresh_token", ""), None)
        if form.get("grant_type") != "refresh_token" or who is None:
            return _reply(400, self.recorded["token-invalid-grant"])
        return _reply(200, self._mint(who, _expand(form.get("scope", "")) or None))

    def _account_of(self, request: Request) -> Account | None:
        headers = {name.lower(): value for name, value in request.headers}
        scheme, _, token = headers.get("authorization", "").partition(" ")
        return self.access.get(token) if scheme == "Bearer" else None

    def _me_handler(self, request: Request) -> FakeReply:
        if self._down():
            return FakeReply(fail="connect")
        status = self.tamper.pop("me_status", None)
        if isinstance(status, int):
            return _reply(status, self.recorded["send-error"])
        who = self._account_of(request)
        if who is None:
            return _reply(401, self.recorded["send-error"])
        body = dict(self.recorded["me"])
        body["id"] = who.account_id
        body["mail"] = who.mail or None
        body["userPrincipalName"] = who.upn or who.mail
        return _reply(200, body)

    def _send_handler(self, request: Request) -> FakeReply:
        if self._down():
            return FakeReply(fail="connect")
        if self.tamper.pop("send_fail", False):
            return FakeReply(fail="body")  # 요청을 받은 뒤 응답이 끊겼다
        who = self._account_of(request)
        status = self.tamper.pop("send_status", None)
        if isinstance(status, int):
            return _reply(status, self.recorded["send-error"])
        if who is None:
            return _reply(401, self.recorded["send-error"])
        headers = {name.lower(): value for name, value in request.headers}
        content_type = headers.get("content-type", "")
        if content_type.split(";")[0].strip() != "text/plain":
            return _reply(400, self.recorded["send-error"])
        self.sent.append(SentMail(base64.b64decode(request.body), content_type, who))
        return FakeReply(202)


def _expand(scope: str) -> str:
    """요청 범위를 Graph 가 돌려주는 표기로 — `openid` 같은 것은 그대로, 나머지는 주소를 붙인다."""
    plain = {"openid", "profile", "email", "offline_access"}
    out = [
        item if item in plain else f"https://graph.microsoft.com/{item}"
        for item in scope.split()
        if item != "offline_access"
    ]
    return " ".join(out)


__all__ = ["CLIENT_ID", "CLIENT_SECRET", "Account", "FakeProviders", "SentMail"]
