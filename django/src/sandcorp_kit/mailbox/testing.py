"""`FakeProviders` — core `FakeNetwork` 위의 가짜 공급자(Microsoft·Graph, Google·Gmail).
실네트워크 없음.

    fakes = FakeProviders(RECORDED, accounts={"adele": Account("87d3…", "adele@example.com")})
    with use_network(fakes.network):
        query = fakes.authorize(authorize_url, account="adele")   # → 콜백 질의 `{code, state}`

공급자는 authorize 주소의 호스트로 가른다(Microsoft·Google 계정을 한 `accounts` 에 둔다 — Google 의
`sub` 가 `account_id`, `email` 이 `mail`). 응답 모양은 녹화 고정본
(`spec/vectors/mailbox/recorded/{microsoft,google}/`)이고, 값만 호출마다 채운다.
`tamper` 는 다음 응답 하나를 바꾼다: `token_scope`(허락 범위 문자열), `token_error`(상태),
`token_error_code`(토큰 끝점 400 의 오류 코드 — `consent_required`·`AADSTS65001` …), `me_status`,
`send_status`(상태 하나 또는 차례로 쓸 목록), `send_reason`(Gmail 오류의 `reason`),
`retry_after`(오류 응답의 `Retry-After` 초), `revoke_status`, `network_down`(연결 실패),
`send_fail`(요청을 보낸 뒤 끊김), Google ID 토큰: `id_claims`(주장 덮어쓰기, 값 `None` 이면 뺀다)·
`id_token`(통째로 바꿈). `revoked` 는 철회 호출을 받은 계정, `token_calls` 는 토큰 끝점 호출 수,
`on_refresh` 는 갱신 요청을 받은 순간 부르는 갈고리.

받기(Graph `Mail.Read`): 계정마다 폴더·메일을 둔다 — `put_folder(account, id, name)`·
`put_mail(account, folder, message_id=…, received_at=…, …)`(공급자 id 를 돌려준다)·
`remove_mail`(delta 에 `@removed` 로 나온다)·`expire_delta(account, folder)`(그 폴더의 이전 시작점이
모두 410 `syncStateNotFound`). `page_size` 는 delta 한 쪽의 메일 수. 읽기 요청 한 번을 바꾸는
tamper: `read_status`(상태 하나 또는 차례로 쓸 목록 — 401·403·429·503 …), `network_down`,
`read_fail`(요청을 받은 뒤 끊김). `delta_log` 는 delta 요청마다 `(폴더, 질의)`.
"""

from __future__ import annotations

import base64
import json
import re
import urllib.parse
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

from sandcorp_kit.core import ids
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.outbound import Network
from sandcorp_kit.core.outbound.testing import FakeNetwork, FakeReply, Handler
from sandcorp_kit.core.outbound.wire import Request
from sandcorp_kit.mailbox.providers import FakeProvider

FAKE_PUBLIC_IP = "93.184.215.14"
CLIENT_ID = "00000000-0000-0000-0000-000000000001"
CLIENT_SECRET = "fake-client-secret"
GOOGLE_CLIENT_ID = "000000000001-fake.apps.googleusercontent.example"
GOOGLE_CLIENT_SECRET = "fake-google-client-secret"
ADMIN_CONSENT_DESCRIPTION = {
    "65001": "AADSTS65001: The user or administrator has not consented to use the application.",
    "90094": "AADSTS90094: The grant requires admin permission.",
}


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
    provider: str


@dataclass(slots=True)
class SentMail:
    """가짜 Graph 가 받은 `sendMail` 한 번 — 본문(Base64 를 푼 MIME)과 요청 머리."""

    mime: bytes
    content_type: str
    account: Account
    provider: str = "microsoft"


@dataclass(slots=True)
class _Folder:
    name: str
    parent: str = ""
    mails: list[dict[str, object]] = field(default_factory=list)
    epoch: int = 0


_GRAPH_MAIL_READ = "https://graph.microsoft.com/mail.read"
_DELTA_PATH = re.compile(r"^/v1\.0/me/mailFolders(?:/([^/()']+)|\('([^/()']+)'\))/messages/delta$")


def _reply(status: int, body: object, retry_after: object = None) -> FakeReply:
    headers = {"Content-Type": "application/json"}
    if isinstance(retry_after, int):
        headers["Retry-After"] = str(retry_after)
    return FakeReply(status, headers, json.dumps(body).encode())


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
            for name in (
                "token",
                "me",
                "token-invalid-grant",
                "token-consent-revoked",
                "send-error",
                "mail-folders",
                "message",
                "delta-gone",
            )
        }
        google = recorded / "google"
        self.google: dict[str, dict[str, object]] = {
            name: cast(dict[str, object], json.loads((google / f"{name}.json").read_text()))
            for name in ("token", "id-token-claims", "send", "send-error", "token-invalid-grant")
        }
        self.codes: dict[str, _Grant] = {}
        self.access: dict[str, Account] = {}
        self.refresh: dict[str, Account] = {}
        self.sent: list[SentMail] = []
        self.revoked: list[Account] = []
        self.token_calls = 0
        self.granted: dict[str, str] = {}  # 접근 토큰 → 허락 범위(Mail.Read 확인용)
        self.folders: dict[Account, dict[str, _Folder]] = {}
        self.page_size = 100
        self.delta_log: list[tuple[str, dict[str, str]]] = []
        self._mail_seq = 0
        # 갱신 요청을 받은 순간 부르는 갈고리(동시 갱신 시험이 다른 쪽의 잠금 대기를 기다린다).
        self.on_refresh: Callable[[], None] | None = None
        self.tamper: dict[str, object] = {}
        endpoints = FakeProvider.endpoints
        login, graph = endpoints["ms_login"], endpoints["graph"]
        _serve(self.net, f"{login}/organizations/oauth2/v2.0/token", self._token_handler)
        _serve(self.net, f"{graph}/v1.0/me", self._me_handler)
        _serve(self.net, f"{graph}/v1.0/me/sendMail", self._send_handler)
        _serve(self.net, f"{graph}/v1.0/me/mailFolders", self._folders_handler)
        _serve(self.net, f"{endpoints['google_oauth']}/token", self._google_token_handler)
        _serve(self.net, f"{endpoints['google_oauth']}/revoke", self._revoke_handler)
        _serve(
            self.net,
            f"{endpoints['gmail']}/gmail/v1/users/me/messages/send",
            self._gmail_send_handler,
        )

    @property
    def network(self) -> Network:
        """`use_network(fakes.network)` 로 꽂는다."""
        return self.net.network

    @property
    def calls(self) -> list[Request]:
        return self.net.calls

    # ── 사람 쪽(브라우저) ──

    def authorize(
        self,
        url: str,
        *,
        account: str,
        deny: bool = False,
        admin_consent: str | None = None,
        error: str = "access_denied",
    ) -> dict[str, str]:
        """authorize 주소를 받아 콜백 질의(`code`·`state` 또는 `error`)를 돌려준다.

        `admin_consent` 는 Microsoft 관리자 동의 요구의 오류 코드 숫자(`"65001"`·`"90094"`)."""
        parts = urllib.parse.urlsplit(url)
        query = dict(urllib.parse.parse_qsl(parts.query))
        state = query.get("state", "")
        google = (
            parts.hostname
            == urllib.parse.urlsplit(FakeProvider.endpoints["google_authorize"]).hostname
        )
        wanted_id = GOOGLE_CLIENT_ID if google else CLIENT_ID
        valid = query.get("client_id") == wanted_id and query.get("response_type") == "code"
        if google:  # 갱신 토큰을 받으려면 offline + 동의 화면이 필요하다
            valid = (
                valid and query.get("access_type") == "offline" and query.get("prompt") == "consent"
            )
        if not valid:
            return {"error": "invalid_request", "state": state}
        if admin_consent is not None:
            return {
                "error": error,
                "error_description": ADMIN_CONSENT_DESCRIPTION[admin_consent],
                "state": state,
            }
        if deny:
            if google:
                return {"error": "access_denied", "state": state}
            return {
                "error": "access_denied",
                "error_description": "AADSTS65004: The user declined to consent.",
                "state": state,
            }
        code = ids.token_urlsafe(16)
        provider = "google" if google else "microsoft"
        self.codes[code] = _Grant(self.accounts[account], query.get("scope", ""), provider)
        return {"code": code, "state": state}

    # ── 받은편지함 꾸미기(시험이 쓴다) ──

    def put_folder(self, account: str, folder_id: str, name: str = "Inbox") -> None:
        """그 계정에 폴더를 만든다(delta 주소 둘 — 시작과 Graph 가 돌려주는 괄호 꼴 — 도 연다)."""
        self.folders.setdefault(self.accounts[account], {})[folder_id] = _Folder(name)
        graph = FakeProvider.endpoints["graph"]
        quoted = urllib.parse.quote(folder_id, safe="")
        _serve(
            self.net, f"{graph}/v1.0/me/mailFolders/{quoted}/messages/delta", self._delta_handler
        )
        _serve(
            self.net,
            f"{graph}/v1.0/me/mailFolders('{folder_id}')/messages/delta",
            self._delta_handler,
        )

    def put_mail(
        self,
        account: str,
        folder_id: str,
        *,
        message_id: str,
        received_at: datetime,
        conversation_id: str = "AAQkAGI2TG93AAA=",
        sender: str = "adele.vance@example.com",
        to: tuple[str, ...] = ("kim@example.com",),
        in_reply_to: str | None = "<a1@example.com>",
        subject: str = "RE: 상담 일정",
        body: str = "안녕하세요",
    ) -> str:
        """폴더에 메일 한 통 — 공급자 id 를 돌려준다. `message_id` 는 `Message-ID`."""
        self._mail_seq += 1
        provider_id = f"AAMkAGI2TG{self._mail_seq:04d}="
        row = json.loads(json.dumps(self.recorded["message"]))
        row.update(
            id=provider_id,
            receivedDateTime=received_at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            subject=subject,
            internetMessageId=message_id,
            conversationId=conversation_id,
        )
        row["from"]["emailAddress"]["address"] = sender
        row["toRecipients"] = [{"emailAddress": {"address": item}} for item in to]
        headers = [{"name": "Message-ID", "value": message_id}]
        if in_reply_to is not None:
            headers.append({"name": "In-Reply-To", "value": in_reply_to})
        row["internetMessageHeaders"] = headers
        row["body"]["content"] = body
        self.folders[self.accounts[account]][folder_id].mails.append(row)
        graph = FakeProvider.endpoints["graph"]
        quoted = urllib.parse.quote(provider_id, safe="")
        _serve(self.net, f"{graph}/v1.0/me/messages/{quoted}", self._message_handler)
        return provider_id

    def remove_mail(self, account: str, folder_id: str, provider_id: str) -> None:
        """메일을 지운다 — 다음 delta 에 `@removed` 로 나온다."""
        found = self.folders[self.accounts[account]][folder_id]
        found.mails.append({"id": provider_id, "@removed": {"reason": "deleted"}})

    def expire_delta(self, account: str, folder_id: str) -> None:
        """이전에 내준 이 폴더의 시작점(deltaLink·이어받기)을 모두 만료시킨다(410)."""
        self.folders[self.accounts[account]][folder_id].epoch += 1

    def revoke(self, account: str) -> None:
        """이 계정에 내준 갱신 토큰을 모두 거둔다(다음 갱신은 `invalid_grant`)."""
        target = self.accounts[account]
        self.refresh = {token: who for token, who in self.refresh.items() if who != target}

    # ── 공급자 쪽 ──

    def _down(self) -> bool:
        return bool(self.tamper.pop("network_down", False))

    def _pop(self, name: str) -> object:
        """`tamper[name]` 한 번 쓰기 — 목록이면 앞에서 하나씩."""
        found = self.tamper.get(name)
        if isinstance(found, list):
            head = found.pop(0) if found else None
            if not found:
                self.tamper.pop(name, None)
            return head
        return self.tamper.pop(name, None)

    def _token_failure(self, invalid: object) -> FakeReply | None:
        """토큰 끝점이 오류로 답하게 한 것(`token_error`·`token_error_code`)이 있으면 그 응답."""
        status = self.tamper.pop("token_error", None)
        code = self.tamper.pop("token_error_code", None)
        retry = self.tamper.pop("retry_after", None)
        if isinstance(code, str):
            body = (
                self.recorded[
                    "token-consent-revoked"
                ]  # Microsoft 는 동의 철회를 `error_codes` 로 알린다
                if code == "AADSTS65001"
                else {"error": code}
            )
            return _reply(400, body, retry)
        if isinstance(status, int):
            return _reply(status, invalid if status == 400 else {"error": "server_error"}, retry)
        return None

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
        self.granted[access] = str(body.get("scope", "")).lower()
        return body

    def _token_handler(self, request: Request) -> FakeReply:
        if self._down():
            return FakeReply(fail="connect")
        if request.method != "POST":
            return _reply(405, {"error": "method_not_allowed"})
        form = dict(urllib.parse.parse_qsl(request.body.decode()))
        self.token_calls += 1
        if (failure := self._token_failure(self.recorded["token-invalid-grant"])) is not None:
            return failure
        if form.get("client_id") != CLIENT_ID or form.get("client_secret") != CLIENT_SECRET:
            return _reply(401, {"error": "invalid_client"})
        if form.get("grant_type") == "authorization_code":
            grant = self.codes.pop(form.get("code", ""), None)
            if grant is None or grant.provider != "microsoft":
                return _reply(400, self.recorded["token-invalid-grant"])
            return _reply(200, self._mint(grant.account, _expand(grant.scope) or None))
        if form.get("grant_type") == "refresh_token" and self.on_refresh is not None:
            self.on_refresh()
        who = self.refresh.pop(form.get("refresh_token", ""), None)
        if form.get("grant_type") != "refresh_token" or who is None:
            return _reply(400, self.recorded["token-invalid-grant"])
        return _reply(200, self._mint(who, _expand(form.get("scope", "")) or None))

    def _google_token_handler(self, request: Request) -> FakeReply:
        if self._down():
            return FakeReply(fail="connect")
        if request.method != "POST":
            return _reply(405, {"error": "method_not_allowed"})
        form = dict(urllib.parse.parse_qsl(request.body.decode()))
        self.token_calls += 1
        if (failure := self._token_failure(self.google["token-invalid-grant"])) is not None:
            return failure
        if (
            form.get("client_id") != GOOGLE_CLIENT_ID
            or form.get("client_secret") != GOOGLE_CLIENT_SECRET
        ):
            return _reply(401, {"error": "invalid_client"})
        if form.get("grant_type") == "authorization_code":
            grant = self.codes.pop(form.get("code", ""), None)
            if grant is None or grant.provider != "google":
                return _reply(400, self.google["token-invalid-grant"])
            return _reply(200, self._google_mint(grant.account, _expand_google(grant.scope)))
        if form.get("grant_type") == "refresh_token" and self.on_refresh is not None:
            self.on_refresh()
        # Google 은 갱신 토큰을 돌리지 않는다(같은 것을 계속 쓴다).
        who = self.refresh.get(form.get("refresh_token", ""))
        if form.get("grant_type") != "refresh_token" or who is None:
            return _reply(400, self.google["token-invalid-grant"])
        return _reply(200, self._google_mint(who, None, refresh=False))

    def _google_mint(
        self, account: Account, scope: str | None, *, refresh: bool = True
    ) -> dict[str, object]:
        body = dict(self.google["token"])
        access = ids.token_urlsafe(18)
        self.access[access] = account
        body["access_token"] = access
        if refresh:
            token = ids.token_urlsafe(18)
            self.refresh[token] = account
            body["refresh_token"] = token
        else:
            body.pop("refresh_token", None)
        override = self.tamper.pop("token_scope", None)
        if isinstance(override, str):
            body["scope"] = override
        elif scope:
            body["scope"] = scope
        body["id_token"] = self._id_token(account)
        return body

    def _id_token(self, account: Account) -> str:
        """서명은 가짜 — 우리 쪽도 서명을 보지 않는다. 주장은 `tamper["id_claims"]` 로 바꾼다."""
        raw = self.tamper.pop("id_token", None)
        if isinstance(raw, str):
            return raw
        claims = dict(self.google["id-token-claims"])
        moment = int(now().timestamp())
        claims.update(sub=account.account_id, email=account.mail, iat=moment, exp=moment + 3599)
        changes = self.tamper.pop("id_claims", None)
        if isinstance(changes, dict):
            claims.update(changes)
            claims = {key: value for key, value in claims.items() if value is not None}
        return ".".join(
            [
                _b64(json.dumps({"alg": "RS256", "typ": "JWT"}).encode()),
                _b64(json.dumps(claims).encode()),
                "fake-signature",
            ]
        )

    def _gmail_send_handler(self, request: Request) -> FakeReply:
        if self._down():
            return FakeReply(fail="connect")
        if self.tamper.pop("send_fail", False):
            return FakeReply(fail="body")
        who = self._account_of(request)
        status = self._pop("send_status")
        if isinstance(status, int):
            return _reply(status, self._gmail_error(), self.tamper.pop("retry_after", None))
        if who is None:
            return _reply(401, {"error": {"code": 401, "message": "Invalid Credentials"}})
        headers = {name.lower(): value for name, value in request.headers}
        if headers.get("content-type", "").split(";")[0].strip() != "application/json":
            return _reply(400, {"error": {"code": 400, "message": "Bad Request"}})
        raw = json.loads(request.body).get("raw", "")
        mime = base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4))
        self.sent.append(SentMail(mime, headers["content-type"], who, "google"))
        return _reply(200, self.google["send"])

    def _gmail_error(self) -> object:
        """녹화한 Gmail 오류 응답 — `send_reason` 이 있으면 `errors[0].reason` 만 바꾼다."""
        body = json.loads(json.dumps(self.google["send-error"]))
        reason = self.tamper.pop("send_reason", None)
        if isinstance(reason, str):
            body["error"]["errors"][0]["reason"] = reason
        return body

    def _revoke_handler(self, request: Request) -> FakeReply:
        if self._down():
            return FakeReply(fail="connect")
        status = self.tamper.pop("revoke_status", None)
        if isinstance(status, int):
            return _reply(status, {"error": "invalid_token"})
        form = dict(urllib.parse.parse_qsl(request.body.decode()))
        who = self.refresh.get(form.get("token", ""))
        if who is None:
            return _reply(400, {"error": "invalid_token"})
        self.revoked.append(who)
        self.revoke(next(name for name, found in self.accounts.items() if found == who))
        self.access = {token: found for token, found in self.access.items() if found != who}
        return _reply(200, {})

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
        status = self._pop("send_status")
        if isinstance(status, int):
            return _reply(status, self.recorded["send-error"], self.tamper.pop("retry_after", None))
        if who is None:
            return _reply(401, self.recorded["send-error"])
        headers = {name.lower(): value for name, value in request.headers}
        content_type = headers.get("content-type", "")
        if content_type.split(";")[0].strip() != "text/plain":
            return _reply(400, self.recorded["send-error"])
        self.sent.append(SentMail(base64.b64decode(request.body), content_type, who))
        return FakeReply(202)

    # ── 읽기(Graph) ──

    def _read_gate(self, request: Request) -> FakeReply | Account:
        """읽기 요청이 지나는 문 — 연결 실패·끊김·바꿔 둔 상태·토큰·`Mail.Read` 확인."""
        if self._down():
            return FakeReply(fail="connect")
        if self.tamper.pop("read_fail", False):
            return FakeReply(fail="body")
        status = self._pop("read_status")
        if isinstance(status, int):
            return _reply(status, self.recorded["send-error"], self.tamper.pop("retry_after", None))
        who = self._account_of(request)
        if who is None:
            return _reply(401, self.recorded["send-error"])
        _, _, token = dict((n.lower(), v) for n, v in request.headers)["authorization"].partition(
            " "
        )
        if _GRAPH_MAIL_READ not in self.granted.get(token, "").split():
            return _reply(403, {"error": {"code": "ErrorAccessDenied", "message": "Access denied"}})
        return who

    def _folders_handler(self, request: Request) -> FakeReply:
        gate = self._read_gate(request)
        if isinstance(gate, FakeReply):
            return gate
        mine = self.folders.get(gate, {})
        rows = [
            {"id": key, "displayName": found.name, "parentFolderId": found.parent}
            for key, found in mine.items()
        ]
        query = dict(urllib.parse.parse_qsl(request.target.partition("?")[2]))
        start = int(query.get("$skip", "0"))
        size = self.page_size
        body: dict[str, object] = {
            "@odata.context": self.recorded["mail-folders"]["@odata.context"],
            "value": rows[start : start + size],
        }
        if start + size < len(rows):
            graph = FakeProvider.endpoints["graph"]
            body["@odata.nextLink"] = f"{graph}/v1.0/me/mailFolders?$skip={start + size}"
        return _reply(200, body)

    def _delta_handler(self, request: Request) -> FakeReply:
        gate = self._read_gate(request)
        if isinstance(gate, FakeReply):
            return gate
        path, _, raw = request.target.partition("?")
        found = _DELTA_PATH.match(path)
        assert found is not None
        folder_id = urllib.parse.unquote(found.group(1) or found.group(2))
        folder = self.folders.get(gate, {}).get(folder_id)
        if folder is None:
            return _reply(404, {"error": {"code": "ErrorItemNotFound", "message": "not found"}})
        query = dict(urllib.parse.parse_qsl(raw))
        self.delta_log.append((folder_id, query))
        token = query.get("$deltatoken") or query.get("$skiptoken")
        if token is not None:
            epoch, start, since = (int(part) for part in token.split("."))
            if epoch != folder.epoch:
                return _reply(410, self.recorded["delta-gone"])
        else:
            wanted = re.fullmatch(r"receivedDateTime ge (\S+)", query.get("$filter", ""))
            assert wanted is not None, "delta 는 receivedDateTime ge 로 열어야 한다"
            since = int(datetime.fromisoformat(wanted.group(1)).timestamp())
            epoch, start = folder.epoch, 0
        picked: list[dict[str, object]] = []
        index = start
        while index < len(folder.mails) and len(picked) < self.page_size:
            row = folder.mails[index]
            index += 1
            if "@removed" in row or _received(row) >= since:
                picked.append(self._select(row, query.get("$select")))
        graph = FakeProvider.endpoints["graph"]
        link = f"{graph}/v1.0/me/mailFolders('{folder_id}')/messages/delta"
        body: dict[str, object] = {"value": picked}
        if index < len(folder.mails):
            body["@odata.nextLink"] = f"{link}?$skiptoken={epoch}.{index}.{since}"
        else:
            body["@odata.deltaLink"] = f"{link}?$deltatoken={epoch}.{index}.{since}"
        return _reply(200, body)

    def _message_handler(self, request: Request) -> FakeReply:
        gate = self._read_gate(request)
        if isinstance(gate, FakeReply):
            return gate
        path, _, raw = request.target.partition("?")
        wanted = urllib.parse.unquote(path.rsplit("/", 1)[1])
        for folder in self.folders.get(gate, {}).values():
            for row in folder.mails:
                if row["id"] == wanted and "@removed" not in row:
                    return _reply(
                        200, self._select(row, dict(urllib.parse.parse_qsl(raw)).get("$select"))
                    )
        return _reply(404, {"error": {"code": "ErrorItemNotFound", "message": "not found"}})

    @staticmethod
    def _select(row: dict[str, object], select: str | None) -> dict[str, object]:
        """`$select` 에 든 칸만(`id` 는 늘 있다) — 본문을 고르지 않으면 본문이 없다."""
        if "@removed" in row or select is None:
            return dict(row)
        keep = {*select.split(","), "id"}
        return {key: value for key, value in row.items() if key in keep}


def _received(row: dict[str, object]) -> int:
    return int(datetime.fromisoformat(str(row["receivedDateTime"])).timestamp())


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _expand_google(scope: str) -> str:
    """요청 범위를 Google 이 돌려주는 표기로 — `email` 은 `userinfo.email` 주소로 바뀐다."""
    mapped = {"email": "https://www.googleapis.com/auth/userinfo.email"}
    return " ".join(mapped.get(item, item) for item in scope.split())


def _expand(scope: str) -> str:
    """요청 범위를 Graph 가 돌려주는 표기로 — `openid` 같은 것은 그대로, 나머지는 주소를 붙인다."""
    plain = {"openid", "profile", "email", "offline_access"}
    out = [
        item if item in plain else f"https://graph.microsoft.com/{item}"
        for item in scope.split()
        if item != "offline_access"
    ]
    return " ".join(out)


__all__ = [
    "ADMIN_CONSENT_DESCRIPTION",
    "CLIENT_ID",
    "CLIENT_SECRET",
    "GOOGLE_CLIENT_ID",
    "GOOGLE_CLIENT_SECRET",
    "Account",
    "FakeProviders",
    "SentMail",
]
