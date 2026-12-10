"""`FakeProviders` — core `FakeNetwork` 위의 가짜 공급자(Microsoft·Graph, Google·Gmail).
실네트워크 없음.

    fakes = FakeProviders(RECORDED, accounts={"adele": Account("87d3…", "adele@example.com")})
    with use_network(fakes.network):
        query = fakes.authorize(authorize_url, account="adele")   # → 콜백 질의 `{code, state}`

공급자는 authorize 주소의 호스트로 가른다(Microsoft·Google 계정을 한 `accounts` 에 둔다 — Google 의
`sub` 가 `account_id`, `email` 이 `mail`). 응답 모양은 녹화 고정본
(`RECORDED` = 패키지의 `recorded/{microsoft,google}/`, 원본 `spec/vectors/mailbox/recorded/`)이고,
값만 호출마다 채운다.
`tamper` 는 다음 응답 하나를 바꾼다: `token_scope`(허락 범위 문자열), `token_error`(상태),
`token_error_code`(토큰 끝점 400 의 오류 코드 — `consent_required`·`AADSTS65001` …), `me_status`,
`send_status`(상태 하나 또는 차례로 쓸 목록), `send_reason`(Gmail 오류의 `reason`),
`retry_after`(오류 응답의 `Retry-After` 초), `revoke_status`, `network_down`(연결 실패),
`send_fail`(요청을 보낸 뒤 끊김), Google ID 토큰: `id_claims`(주장 덮어쓰기, 값 `None` 이면 뺀다)·
`id_token`(통째로 바꿈). `revoked` 는 철회 호출을 받은 계정, `token_calls` 는 토큰 끝점 호출 수,
`on_refresh` 는 갱신 요청을 받은 순간 부르는 갈고리.

받기(Graph `Mail.Read`): 계정마다 폴더·메일을 둔다 —
`put_folder(account, id, name, parent=…, kind=…)`(`parent` 는 하위 폴더, `kind` 는 잘 알려진
폴더 이름)·`put_mail(account, folder, message_id=…, received_at=…, …)`(공급자 id 를 돌려준다)·
`remove_mail`(delta 에 `@removed` 로 나온다)·`expire_delta(account, folder)`(그 폴더의 이전 시작점이
모두 410 `syncStateNotFound`). `page_size` 는 delta·폴더 목록 한 쪽의 항목 수. 읽기 요청 한 번을
바꾸는 tamper: `read_status`(상태 하나 또는 차례로 쓸 목록 — 401·403·429·503 …),
`graph_code`(그 오류의 `error.code`), `network_down`,
`read_fail`(요청을 받은 뒤 끊김), `folder_loop`(참이면 폴더 목록이 늘 같은 `@odata.nextLink` 를
되돌린다 — 거두지 않는 상태 값). `delta_log` 는 delta 요청마다 `(폴더, 질의)`.
"""

from __future__ import annotations

import base64
import email
import email.policy
import email.utils
import json
import re
import urllib.parse
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

from sandcorp_kit.core import ids
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.outbound import Network
from sandcorp_kit.core.outbound.testing import FakeNetwork, FakeReply, Handler
from sandcorp_kit.core.outbound.wire import Request
from sandcorp_kit.mailbox.provider import FOLDER_KINDS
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
    reply_to: str | None = None  # 답장이면 원 메시지의 공급자 id


@dataclass(slots=True)
class _Folder:
    name: str
    parent: str = (
        ""  # 상위 폴더 id — 비면 최상위(Graph 에서는 사서함 뿌리 `ROOT_FOLDER_ID` 가 부모)
    )
    kind: str | None = None  # 잘 알려진 폴더 이름(`provider.FOLDER_KINDS`) — 표시 이름과 무관하다
    mails: list[dict[str, object]] = field(default_factory=list)
    epoch: int = 0


# 녹음 고정본(공급자 응답을 문서 예시 꼴로 적은 JSON) — 휠에 실려 가고, 원본은
# `spec/vectors/mailbox/recorded/` 다(같은지는 `tests/mailbox/test_mailbox_recorded.py` 가 지킨다).
RECORDED = Path(__file__).resolve().parent / "recorded"
ROOT_FOLDER_ID = "AAMkAGI2THVSAAA="  # 녹음 고정본의 사서함 뿌리 폴더(최상위 폴더의 부모)
_GRAPH_MAIL_READ = "https://graph.microsoft.com/mail.read"
_SEND_SCOPES = frozenset({"Mail.Send", "https://www.googleapis.com/auth/gmail.send"})
_LIST_PATH = re.compile(r"^/v1\.0/me/mailFolders/(inbox|sentitems)/messages$")
_CHILDREN_PATH = re.compile(r"^/v1\.0/me/mailFolders/([^/()']+)/childFolders$")
_WELL_KNOWN_PATH = re.compile(r"^/v1\.0/me/mailFolders/(\w+)$")
_WINDOW = re.compile(r"(\w+) ge (\S+)(?: and \w+ le (\S+))?")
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
        """`recorded` 는 보통 `RECORDED`(패키지에 실린 녹음 고정본)."""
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
                "child-folders",
                "folder-not-found",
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
        self.sentbox: dict[Account, list[dict[str, object]]] = {}  # 보낸편지함(sentitems)
        self.raw: dict[str, bytes] = {}  # 공급자 id → MIME 원문(`$value`)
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
        for well_known in FOLDER_KINDS:
            _serve(self.net, f"{graph}/v1.0/me/mailFolders/{well_known}", self._well_known_handler)
        for well_known in ("inbox", "sentitems"):
            _serve(
                self.net, f"{graph}/v1.0/me/mailFolders/{well_known}/messages", self._list_handler
            )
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
        partial: bool = False,
    ) -> dict[str, str]:
        """authorize 주소를 받아 콜백 질의(`code`·`state` 또는 `error`)를 돌려준다.

        `admin_consent` 는 Microsoft 관리자 동의 요구의 오류 코드 숫자(`"65001"`·`"90094"`).
        `partial` 은 동의 화면에서 보내기 범위(`Mail.Send`·`gmail.send`)를 뺀 경우 — 코드는 나오되
        교환하면 허락 범위가 모자란다."""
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
        scope = query.get("scope", "")
        if partial:
            scope = " ".join(item for item in scope.split() if item not in _SEND_SCOPES)
        self.codes[code] = _Grant(self.accounts[account], scope, provider)
        return {"code": code, "state": state}

    # ── 받은편지함 꾸미기(시험이 쓴다) ──

    def put_folder(
        self,
        account: str,
        folder_id: str,
        name: str = "Inbox",
        *,
        parent: str = "",
        kind: str | None = None,
    ) -> None:
        """그 계정에 폴더를 만든다(delta·`childFolders` 주소도 연다). `parent` 가 있으면 그 폴더의
        하위 폴더(먼저 만들어 둔 폴더여야 한다), `kind` 는 잘 알려진 폴더 이름 — 표시 이름과
        무관하게 `mailFolders/<이름>` 조회가 이 폴더를 가리킨다."""
        mine = self.folders.setdefault(self.accounts[account], {})
        if parent and parent not in mine:
            raise ValueError(f"상위 폴더 {parent!r} 가 없다 — 먼저 만든다")
        if kind is not None and kind not in FOLDER_KINDS:
            raise ValueError(f"kind 는 {FOLDER_KINDS} 중 하나: {kind!r}")
        mine[folder_id] = _Folder(name, parent, kind)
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
        _serve(
            self.net, f"{graph}/v1.0/me/mailFolders/{quoted}/childFolders", self._children_handler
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
        content_type: str | None = None,
        raw: bytes | None = None,
        headers: Sequence[tuple[str, str]] = (),
        sender_name: str | None = None,
    ) -> str:
        """폴더에 메일 한 통 — 공급자 id 를 돌려준다. `message_id` 는 `Message-ID`.

        `headers` 는 `Message-ID`·`In-Reply-To`·`Content-Type` 뒤에 그 순서대로 더하는 임의
        머리(이름·값), `sender_name` 은 보낸 이의 표시 이름(안 주면 녹화본의 이름)."""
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
        if sender_name is not None:
            row["from"]["emailAddress"]["name"] = sender_name
        row["toRecipients"] = [{"emailAddress": {"address": item}} for item in to]
        rows = [{"name": "Message-ID", "value": message_id}]
        if in_reply_to is not None:
            rows.append({"name": "In-Reply-To", "value": in_reply_to})
        if content_type is not None:
            rows.append({"name": "Content-Type", "value": content_type})
        rows.extend({"name": name, "value": value} for name, value in headers)
        row["internetMessageHeaders"] = rows
        row["body"]["content"] = body
        self.folders[self.accounts[account]][folder_id].mails.append(row)
        graph = FakeProvider.endpoints["graph"]
        quoted = urllib.parse.quote(provider_id, safe="")
        _serve(self.net, f"{graph}/v1.0/me/messages/{quoted}", self._message_handler)
        _serve(self.net, f"{graph}/v1.0/me/messages/{quoted}/$value", self._value_handler)
        _serve(self.net, f"{graph}/v1.0/me/messages/{quoted}/reply", self._reply_handler)
        if raw is not None:
            self.raw[provider_id] = raw
        return provider_id

    def open_reply_route(self, provider_id: str) -> None:
        """없는 메시지의 답장 주소를 열어 둔다 — 공급자가 404 로 답하는 것을 시험한다."""
        graph = FakeProvider.endpoints["graph"]
        quoted = urllib.parse.quote(provider_id, safe="")
        _serve(self.net, f"{graph}/v1.0/me/messages/{quoted}/reply", self._reply_handler)

    def put_dsn(
        self,
        account: str,
        folder_id: str,
        *,
        received_at: datetime,
        original_to: tuple[str, ...] = ("nobody@example.net",),
        original_message_id: str = "<orig1@example.com>",
        original_in_reply_to: str | None = "<a1@example.com>",
        failed: tuple[str, ...] = ("nobody@example.net",),
        original: str = "headers",
    ) -> str:
        """받은편지함에 배달 실패 보고 한 통. `original` 은 원 메일을 `headers`(머리만)·`full`
        (전체)·`none`(없음) 중 어떻게 싣는지."""
        raw = dsn_mime(
            to=original_to,
            message_id=original_message_id,
            in_reply_to=original_in_reply_to,
            failed=failed,
            original=original,
        )
        header = raw.split(b"\r\n\r\n", 1)[0].decode()
        content_type = re.search(r"Content-Type: ([^\r]*(?:\r\n [^\r]*)*)", header)
        assert content_type is not None
        return self.put_mail(
            account,
            folder_id,
            message_id=f"<dsn-{self._mail_seq + 1}@mx.example.com>",
            received_at=received_at,
            sender="postmaster@example.com",
            to=("adele.vance@example.com",),
            in_reply_to=None,
            subject="Undeliverable: 상담 일정",
            content_type=content_type.group(1).replace("\r\n ", " "),
            raw=raw,
        )

    def put_sent(
        self,
        account: str,
        *,
        message_id: str,
        sent_at: datetime,
        to: tuple[str, ...] = ("kim@example.com",),
        in_reply_to: str | None = None,
        conversation_id: str = "AAQkAGI2TG93AAA=",
        subject: str = "상담 일정",
        cc: tuple[str, ...] = (),
        bcc: tuple[str, ...] = (),
    ) -> str:
        """보낸편지함(`sentitems`)에 메일 한 통을 바로 둔다 — 공급자 id 를 돌려준다."""
        self._mail_seq += 1
        provider_id = f"AAMkAGSENT{self._mail_seq:04d}="
        who = self.accounts[account]
        stamp = sent_at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        headers = [{"name": "Message-ID", "value": message_id}]
        if in_reply_to is not None:
            headers.append({"name": "In-Reply-To", "value": in_reply_to})
        self.sentbox.setdefault(who, []).append(
            {
                "id": provider_id,
                "internetMessageId": message_id,
                "conversationId": conversation_id,
                "subject": subject,
                "from": {"emailAddress": {"address": who.mail or who.upn}},
                "toRecipients": [{"emailAddress": {"address": item}} for item in to],
                "ccRecipients": [{"emailAddress": {"address": item}} for item in cc],
                "bccRecipients": [{"emailAddress": {"address": item}} for item in bcc],
                "receivedDateTime": stamp,
                "sentDateTime": stamp,
                "internetMessageHeaders": headers,
            }
        )
        return provider_id

    def _record_sent(
        self, who: Account, mime: bytes, content_type: str, reply_to: str | None = None
    ) -> None:
        """보내기를 받았다 — 보낸 메일 목록과 보낸편지함에 남긴다."""
        self.sent.append(SentMail(mime, content_type, who, reply_to=reply_to))
        parsed = email.message_from_bytes(mime, policy=email.policy.default)
        conversation = f"AAQkConv{len(self.sent):04d}="
        if reply_to is not None:
            for folder in self.folders.get(who, {}).values():
                for row in folder.mails:
                    if row["id"] == reply_to:
                        conversation = str(row["conversationId"])
        recipients = tuple(
            address
            for _, address in email.utils.getaddresses([str(v) for v in parsed.get_all("To", [])])
        )
        self.put_sent(
            next(key for key, value in self.accounts.items() if value == who),
            message_id=str(parsed.get("Message-ID") or f"<sent-{len(self.sent)}@example.com>"),
            sent_at=now(),
            to=recipients,
            cc=tuple(
                address
                for _, address in email.utils.getaddresses(
                    [str(v) for v in parsed.get_all("Cc", [])]
                )
            ),
            in_reply_to=str(parsed["In-Reply-To"]) if parsed["In-Reply-To"] else None,
            conversation_id=conversation,
            subject=str(parsed.get("Subject", "")),
        )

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

    def _graph_error(self) -> dict[str, object]:
        """Graph 오류 본문 — `tamper["graph_code"]` 가 있으면 그 `error.code`(없으면 기록본의
        `ErrorAccessDenied`)."""
        body = json.loads(json.dumps(self.recorded["send-error"]))
        code = self.tamper.get("graph_code")
        if isinstance(code, str):
            body["error"]["code"] = code
        return cast(dict[str, object], body)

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
        if self.tamper.pop("send_unreadable_reply", False):  # 보내졌는데 응답 본문을 못 읽는다
            return FakeReply(200, {"Content-Type": "text/html"}, b"<html>ok</html>")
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
            return _reply(status, self._graph_error(), self.tamper.pop("retry_after", None))
        if who is None:
            return _reply(401, self.recorded["send-error"])
        headers = {name.lower(): value for name, value in request.headers}
        content_type = headers.get("content-type", "")
        if content_type.split(";")[0].strip() != "text/plain":
            return _reply(400, self.recorded["send-error"])
        self._record_sent(who, base64.b64decode(request.body), content_type)
        if self.tamper.pop("send_reply_lost", False):
            return FakeReply(fail="body")  # 보냈지만 응답을 못 받았다(효과 미상)
        return FakeReply(202)

    def _reply_handler(self, request: Request) -> FakeReply:
        """`POST messages/{id}/reply`(MIME) — 보내기와 같은 바꿔 둔 상태를 따른다."""
        if self._down():
            return FakeReply(fail="connect")
        if self.tamper.pop("send_fail", False):
            return FakeReply(fail="body")
        who = self._account_of(request)
        status = self._pop("send_status")
        if isinstance(status, int):
            return _reply(status, self._graph_error(), self.tamper.pop("retry_after", None))
        if who is None:
            return _reply(401, self.recorded["send-error"])
        headers = {name.lower(): value for name, value in request.headers}
        content_type = headers.get("content-type", "")
        if content_type.split(";")[0].strip() != "text/plain":
            return _reply(400, self.recorded["send-error"])
        original = urllib.parse.unquote(request.target.partition("?")[0].rsplit("/", 2)[1])
        known = {row["id"] for found in self.folders.get(who, {}).values() for row in found.mails}
        if original not in known:
            return _reply(404, {"error": {"code": "ErrorItemNotFound", "message": "not found"}})
        self._record_sent(who, base64.b64decode(request.body), content_type, reply_to=original)
        if self.tamper.pop("send_reply_lost", False):
            return FakeReply(fail="body")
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
            return _reply(status, self._graph_error(), self.tamper.pop("retry_after", None))
        who = self._account_of(request)
        if who is None:
            return _reply(401, self.recorded["send-error"])
        _, _, token = dict((n.lower(), v) for n, v in request.headers)["authorization"].partition(
            " "
        )
        if _GRAPH_MAIL_READ not in self.granted.get(token, "").split():
            return _reply(403, {"error": {"code": "ErrorAccessDenied", "message": "Access denied"}})
        return who

    @staticmethod
    def _folder_row(mine: Mapping[str, _Folder], key: str) -> dict[str, object]:
        found = mine[key]
        return {
            "id": key,
            "displayName": found.name,
            "parentFolderId": found.parent or ROOT_FOLDER_ID,
            "childFolderCount": sum(1 for other in mine.values() if other.parent == key),
        }

    def _folder_page(self, gate: Account, request: Request, parent: str, link: str) -> FakeReply:
        """`parent` 아래 폴더들 — `page_size` 씩 `@odata.nextLink`(`$skip`)로 나눈다."""
        mine = self.folders.get(gate, {})
        rows = [
            self._folder_row(mine, key) for key, found in mine.items() if found.parent == parent
        ]
        query = dict(urllib.parse.parse_qsl(request.target.partition("?")[2]))
        start = int(query.get("$skip", "0"))
        size = self.page_size
        body: dict[str, object] = {
            "@odata.context": self.recorded["mail-folders"]["@odata.context"],
            "value": rows[start : start + size],
        }
        if self.tamper.get("folder_loop"):
            body["@odata.nextLink"] = f"{link}?$skip=0"
        elif start + size < len(rows):
            body["@odata.nextLink"] = f"{link}?$skip={start + size}"
        return _reply(200, body)

    def _folders_handler(self, request: Request) -> FakeReply:
        gate = self._read_gate(request)
        if isinstance(gate, FakeReply):
            return gate
        graph = FakeProvider.endpoints["graph"]
        return self._folder_page(gate, request, "", f"{graph}/v1.0/me/mailFolders")

    def _children_handler(self, request: Request) -> FakeReply:
        gate = self._read_gate(request)
        if isinstance(gate, FakeReply):
            return gate
        found = _CHILDREN_PATH.match(request.target.partition("?")[0])
        assert found is not None
        quoted = found.group(1)
        if urllib.parse.unquote(quoted) not in self.folders.get(gate, {}):
            return _reply(404, self.recorded["folder-not-found"])
        graph = FakeProvider.endpoints["graph"]
        link = f"{graph}/v1.0/me/mailFolders/{quoted}/childFolders"
        return self._folder_page(gate, request, urllib.parse.unquote(quoted), link)

    def _well_known_handler(self, request: Request) -> FakeReply:
        """`mailFolders/<잘 알려진 이름>` — 그 종류의 폴더 하나, 없으면 404 `ErrorItemNotFound`."""
        gate = self._read_gate(request)
        if isinstance(gate, FakeReply):
            return gate
        found = _WELL_KNOWN_PATH.match(request.target.partition("?")[0])
        assert found is not None
        mine = self.folders.get(gate, {})
        for key, folder in mine.items():
            if folder.kind == found.group(1):
                return _reply(200, self._folder_row(mine, key))
        return _reply(404, self.recorded["folder-not-found"])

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

    def _list_handler(self, request: Request) -> FakeReply:
        """`mailFolders/inbox|sentitems/messages` — `$filter` 시각 창·`$orderby desc`·쪽 나누기."""
        gate = self._read_gate(request)
        if isinstance(gate, FakeReply):
            return gate
        path, _, raw = request.target.partition("?")
        found = _LIST_PATH.match(path)
        assert found is not None
        query = dict(urllib.parse.parse_qsl(raw))
        window = _WINDOW.fullmatch(query.get("$filter", ""))
        assert window is not None, "찾기는 시각 창($filter)이 있어야 한다"
        field_name, low, high = window.groups()
        floor = int(datetime.fromisoformat(low).timestamp())
        ceiling = int(datetime.fromisoformat(high).timestamp()) if high else None
        if found.group(1) == "sentitems":
            rows = list(self.sentbox.get(gate, []))
        else:
            rows = [
                row
                for folder_id, folder in self.folders.get(gate, {}).items()
                if (
                    folder.kind == "inbox"
                    if folder.kind is not None
                    else folder_id == "inbox" or folder.name.lower() == "inbox"
                )
                for row in folder.mails
                if "@removed" not in row
            ]
        rows = [
            row
            for row in rows
            if floor <= _stamp_of(row, field_name)
            and (ceiling is None or _stamp_of(row, field_name) <= ceiling)
        ]
        rows.sort(key=lambda row: _stamp_of(row, field_name), reverse=True)
        start = int(query.get("$skip", "0"))
        size = self.page_size
        body: dict[str, object] = {
            "value": [self._select(row, query.get("$select")) for row in rows[start : start + size]]
        }
        if start + size < len(rows):
            graph = FakeProvider.endpoints["graph"]
            more = {**query, "$skip": str(start + size)}
            body["@odata.nextLink"] = f"{graph}{path}?{urllib.parse.urlencode(more, safe='$,')}"
        return _reply(200, body)

    def _value_handler(self, request: Request) -> FakeReply:
        """`messages/{id}/$value` — MIME 원문."""
        gate = self._read_gate(request)
        if isinstance(gate, FakeReply):
            return gate
        wanted = urllib.parse.unquote(request.target.partition("?")[0].rsplit("/", 2)[1])
        mine = {row["id"] for folder in self.folders.get(gate, {}).values() for row in folder.mails}
        if wanted not in mine or wanted not in self.raw:
            return _reply(404, {"error": {"code": "ErrorItemNotFound", "message": "not found"}})
        return FakeReply(200, {"Content-Type": "message/rfc822"}, self.raw[wanted])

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


def _stamp_of(row: dict[str, object], name: str) -> int:
    return int(datetime.fromisoformat(str(row[name])).timestamp())


def dsn_mime(
    *,
    to: tuple[str, ...],
    message_id: str,
    in_reply_to: str | None,
    failed: tuple[str, ...],
    original: str = "headers",
) -> bytes:
    """RFC 3464 꼴의 배달 실패 보고 — `original` 은 `headers`·`full`·`none`."""
    head = f"To: {', '.join(to)}\r\nMessage-ID: {message_id}\r\n"
    if in_reply_to is not None:
        head += f"In-Reply-To: {in_reply_to}\r\n"
    head += "Subject: 상담 일정\r\n"
    status = "".join(
        f"Final-Recipient: rfc822; {item}\r\nAction: failed\r\nStatus: 5.1.1\r\n\r\n"
        for item in failed
    )
    parts = [
        "Content-Type: text/plain; charset=utf-8\r\n\r\nDelivery has failed.\r\n",
        "Content-Type: message/delivery-status\r\n\r\n"
        f"Reporting-MTA: dns; mx.example.com\r\n\r\n{status}",
    ]
    if original == "headers":
        parts.append(f"Content-Type: text/rfc822-headers\r\n\r\n{head}")
    elif original == "full":
        parts.append(f"Content-Type: message/rfc822\r\n\r\n{head}\r\n안녕하세요\r\n")
    text = (
        "From: postmaster@example.com\r\nTo: adele.vance@example.com\r\n"
        "Subject: Undeliverable: 상담 일정\r\nMIME-Version: 1.0\r\n"
        'Content-Type: multipart/report; report-type=delivery-status; boundary="BOUND"\r\n\r\n'
        + "".join(f"--BOUND\r\n{part}" for part in parts)
        + "--BOUND--\r\n"
    )
    return text.encode()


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
    "dsn_mime",
]
