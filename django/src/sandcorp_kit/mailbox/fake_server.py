"""검토 환경의 가짜 공급자 서버(spec/modules/mailbox.md 「시험 이음매·검토 환경」).

`kit_mailbox fake-server` 가 이 서버를 띄우고, 앱은 `MAILBOX["ENDPOINTS"]` 로 공급자 주소 다섯을
이 서버(`<기본 주소>/<이름>`)로 돌린다. 토큰·`/me`·보내기·폴더·delta 는 시험이 쓰는
`FakeProviders` 가 그대로 답하고(실계정·실네트워크 없음), 브라우저가 가는 동의 화면(authorize·
관리자 동의)만 이 서버가 HTML 로 낸다. 동의 화면에서 고르는 것: 계정·허용·거부·범위 일부만(보내기
범위를 뺌)·`AADSTS65001`(관리자 동의 필요). **다른 테넌트에 이미 연결된 계정**은 계정 목록의 한
항목일 뿐이다(`TAKEN` — 데모 시드가 다른 테넌트에 이 계정을 연결해 둔다).

`fake-*` 명령은 `/_fake/…` 제어 끝점(JSON)을 부른다 — 메일 넣기(`put`)·보기(`show`)·토큰 철회
(`revoke`)·delta 시작점 만료(`expire`)·다음 보내기 시간 초과(`timeout`).

`FakeServer.handle` 은 소켓 없이 부를 수 있는 함수이고, `serve` 가 그것을 `http.server` 로 감싼다.
"""

from __future__ import annotations

import html
import json
import threading
import urllib.parse
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import cast

from sandcorp_kit.core import ids
from sandcorp_kit.core.errors import KitConfigError
from sandcorp_kit.core.outbound import Limits, OutboundFailed, configured, parse
from sandcorp_kit.mailbox import conf, outbound
from sandcorp_kit.mailbox.conf import ENDPOINT_NAMES
from sandcorp_kit.mailbox.providers import FakeProvider
from sandcorp_kit.mailbox.testing import FAKE_PUBLIC_IP, RECORDED, Account, FakeProviders

CONTROL = "_fake"
INBOX_ID = "AAMkAGI2TG93AAA="
SENT_ID = "AAMkAGI2TG93BBB="
MS_AUTHORIZE = "/ms_login/organizations/oauth2/v2.0/authorize"
GOOGLE_AUTHORIZE = "/google_authorize/o/oauth2/v2/auth"
MS_ADMIN_CONSENT = "/ms_login/organizations/v2.0/adminconsent"
CHOICES = ("allow", "deny", "partial", "admin_consent")

ADELE = Account(
    "87d349ed-44d7-43e1-9a83-5f2406dee5bd",
    "adele.vance@example.com",
    "adele.vance@example.onmicrosoft.com",
)
# 다른 테넌트에 이미 연결된 계정 — 데모 시드가 한 테넌트에 이 줄을 만들어 둔다.
TAKEN = Account("5e1c0a52-0000-4000-8000-000000000003", "taken.owner@example.com")
GINA = Account("110169484474386276334", "gina.lee@example.com")

# 키 → (계정, 공급자, 동의 화면에 적는 설명)
DEFAULT_ACCOUNTS: Mapping[str, tuple[Account, str, str]] = {
    "adele": (ADELE, "microsoft", "Adele Vance — 아직 어느 곳에도 연결되지 않은 계정"),
    "taken": (TAKEN, "microsoft", "Taken Owner — 다른 테넌트에 이미 연결된 계정"),
    "gina": (GINA, "google", "Gina Lee — 아직 어느 곳에도 연결되지 않은 계정"),
}


@dataclass(frozen=True, slots=True)
class Answer:
    """응답 한 건 — `status` 0 은 연결을 그냥 끊는다(요청을 받은 뒤 응답이 없는 시간 초과)."""

    status: int
    headers: Mapping[str, str]
    body: bytes


def _json(status: int, body: object) -> Answer:
    return Answer(
        status,
        {"Content-Type": "application/json"},
        json.dumps(body, ensure_ascii=False).encode(),
    )


def _page(title: str, content: str, status: int = 200) -> Answer:
    text = (
        "<!doctype html><html lang=ko><meta charset=utf-8>"
        f"<title>{html.escape(title)}</title>"
        "<style>body{font:16px sans-serif;max-width:32rem;margin:2rem auto;padding:0 1rem}"
        "label{display:block;margin:.5rem 0}button{margin:.5rem .5rem 0 0;padding:.4rem .8rem}"
        "</style>"
        f"<h1>{html.escape(title)}</h1>{content}</html>"
    )
    return Answer(status, {"Content-Type": "text/html; charset=utf-8"}, text.encode())


def _redirect(target: str, query: Mapping[str, str]) -> Answer:
    joiner = "&" if "?" in target else "?"
    return Answer(302, {"Location": f"{target}{joiner}{urllib.parse.urlencode(query)}"}, b"")


class FakeServer:
    """가짜 Microsoft·Google 한 서버 — 상태(계정·메일·토큰)는 메모리뿐, 요청은 하나씩 처리한다."""

    def __init__(
        self,
        recorded: Path = RECORDED,
        accounts: Mapping[str, tuple[Account, str, str]] | None = None,
    ) -> None:
        chosen = dict(DEFAULT_ACCOUNTS if accounts is None else accounts)
        self.fakes = FakeProviders(recorded, {key: row[0] for key, row in chosen.items()})
        self.kinds = {key: (row[1], row[2]) for key, row in chosen.items()}
        self._lock = threading.RLock()

    # --- 들어오는 요청 ---

    def handle(self, method: str, target: str, headers: Mapping[str, str], body: bytes) -> Answer:
        with self._lock:
            path = target.split("?", 1)[0]
            first = path.lstrip("/").split("/", 1)[0]
            if first == CONTROL:
                return self._control(method, path[len(CONTROL) + 1 :], body)
            if path in (MS_AUTHORIZE, GOOGLE_AUTHORIZE):
                return self._authorize(method, target, body)
            if path == MS_ADMIN_CONSENT:
                return self._admin_consent(method, target, body)
            if first in ENDPOINT_NAMES:
                return self._proxy(first, method, path[len(first) + 1 :], target, headers, body)
            return _json(404, {"error": "not_found"})

    def _proxy(
        self,
        name: str,
        method: str,
        path: str,
        target: str,
        headers: Mapping[str, str],
        body: bytes,
    ) -> Answer:
        """토큰·`/me`·보내기·폴더·delta·철회 — `FakeProviders` 의 핸들러가 가짜 호스트로 받는다."""
        from sandcorp_kit.core.outbound.wire import Request

        host = urllib.parse.urlsplit(FakeProvider.endpoints[name]).hostname or ""
        query = target.split("?", 1)[1] if "?" in target else ""
        request = Request(
            ip=FAKE_PUBLIC_IP,
            scheme="https",
            host=host,
            port=443,
            method=method,
            target=path + (f"?{query}" if query else ""),
            headers=tuple(headers.items()),
            body=body,
            connect_timeout=1.0,
            deadline=float("inf"),
            max_bytes=1 << 30,
        )
        try:
            raw = self.fakes.net.connect(request)
        except OutboundFailed as error:
            if error.stage == "connect":  # 그 주소를 모른다
                return _json(404, {"error": "not_found"})
            return Answer(0, {}, b"")  # 받은 뒤 끊김(시간 초과 흉내)
        self.fakes.net.calls.clear()  # 오래 도는 서버가 요청 기록을 쌓지 않게
        body = raw.body
        public = next((v for k, v in headers.items() if k.lower() == "host"), "")
        if public and name == "graph":  # 돌려준 이어받기·시작점 주소가 이 서버를 가리키게
            body = body.replace(
                FakeProvider.endpoints["graph"].encode(), f"http://{public}/graph".encode()
            )
        sent = {k: v for k, v in raw.headers.items() if k.lower() != "content-length"}
        return Answer(raw.status, sent, body)

    # --- 동의 화면 ---

    def _authorize(self, method: str, target: str, body: bytes) -> Answer:
        path, _, query = target.partition("?")
        google = path == GOOGLE_AUTHORIZE
        provider = "google" if google else "microsoft"
        if method == "POST":
            form = dict(urllib.parse.parse_qsl(body.decode()))
            query = form.get("q", "")
            return self._decide(google, query, form.get("account", ""), form.get("choice", ""))
        params = dict(urllib.parse.parse_qsl(query))
        if not params.get("redirect_uri", "").startswith(("http://", "https://")):
            return _page("잘못된 요청", "<p>redirect_uri 가 없다</p>", 400)
        options = "".join(
            f'<label><input type=radio name=account value="{html.escape(key)}"'
            f"{' checked' if index == 0 else ''}> {html.escape(note)}</label>"
            for index, (key, (_, note)) in enumerate(
                (k, v) for k, v in self.kinds.items() if v[0] == provider
            )
        )
        scopes = html.escape(params.get("scope", ""))
        return _page(
            "가짜 동의 화면",
            f"<p>요청 범위: {scopes}</p>"
            "<form method=post>"
            f'<input type=hidden name=q value="{html.escape(query)}">'
            f"{options}"
            "<button name=choice value=allow>허용</button>"
            "<button name=choice value=deny>거부</button>"
            "<button name=choice value=partial>범위 일부만 허용(보내기 뺌)</button>"
            + (
                ""
                if google
                else "<button name=choice value=admin_consent>관리자 동의 필요</button>"
            )
            + "</form>",
        )

    def _decide(self, google: bool, query: str, account: str, choice: str) -> Answer:
        host = FakeProvider.endpoints["google_authorize" if google else "ms_login"]
        host_name = urllib.parse.urlsplit(host).hostname
        url = f"https://{host_name}/authorize?{query}"
        redirect = dict(urllib.parse.parse_qsl(query)).get("redirect_uri", "")
        if not redirect.startswith(("http://", "https://")) or choice not in CHOICES:
            return _page("잘못된 요청", "<p>고른 것이 맞지 않는다</p>", 400)
        if account not in self.kinds:
            return _page("잘못된 요청", "<p>없는 계정</p>", 400)
        answer = self.fakes.authorize(
            url,
            account=account,
            deny=choice == "deny",
            partial=choice == "partial",
            admin_consent="65001" if choice == "admin_consent" else None,
            error="access_denied",
        )
        return _redirect(redirect, answer)

    def _admin_consent(self, method: str, target: str, body: bytes) -> Answer:
        query = target.partition("?")[2]
        if method == "POST":
            query = dict(urllib.parse.parse_qsl(body.decode())).get("q", "")
        redirect = dict(urllib.parse.parse_qsl(query)).get("redirect_uri", "")
        if not redirect.startswith(("http://", "https://")):
            return _page("잘못된 요청", "<p>redirect_uri 가 없다</p>", 400)
        if method == "POST":
            return _redirect(redirect, {"admin_consent": "True", "tenant": "fake-tenant"})
        return _page(
            "가짜 관리자 동의",
            "<form method=post>"
            f'<input type=hidden name=q value="{html.escape(query)}">'
            "<button>조직을 대신해 동의</button></form>",
        )

    # --- 제어 끝점(`fake-*` 명령) ---

    def _control(self, method: str, path: str, body: bytes) -> Answer:
        try:
            data = cast(dict[str, object], json.loads(body or b"{}"))
        except ValueError:
            return _json(400, {"error": "bad_json"})
        try:
            if method == "GET" and path == "/show":
                return _json(200, self.show())
            if method != "POST":
                return _json(405, {"error": "method_not_allowed"})
            if path == "/put":
                return _json(200, {"id": self.put(data)})
            if path == "/revoke":
                self.fakes.revoke(self._key(data))
                return _json(200, {"ok": True})
            if path == "/expire":
                return _json(200, {"folders": self.expire(self._key(data))})
            if path == "/timeout":
                self.fakes.tamper["send_fail"] = True
                return _json(200, {"ok": True})
        except KeyError as error:
            return _json(404, {"error": "not_found", "what": str(error.args[0])})
        except (ValueError, TypeError) as error:
            return _json(400, {"error": "bad_request", "detail": str(error)})
        return _json(404, {"error": "not_found"})

    def _key(self, data: Mapping[str, object]) -> str:
        """계정 키 — 키 자체나 주소(`mail`·`upn`)로 부른다."""
        wanted = str(data.get("account", ""))
        for key, who in self.fakes.accounts.items():
            if wanted in (key, who.mail, who.upn) and wanted:
                return key
        raise KeyError(f"account {wanted}")

    def put(self, data: Mapping[str, object]) -> str:
        """메일 한 통을 넣는다 — `kind` 가 `mail`(받은편지)·`dsn`(반송 보고)·`sent`(보낸편지함)."""
        account = self._key(data)
        kind = str(data.get("kind", "mail"))
        folder = str(data.get("folder") or INBOX_ID)
        when_text = data.get("at")
        when = datetime.fromisoformat(str(when_text)) if when_text else _now()
        if when.tzinfo is None:
            raise ValueError("at 는 시간대가 있는 시각이어야 한다")
        who = self.fakes.accounts[account]
        message_id = str(data.get("message_id") or f"<fake-{ids.token_urlsafe(6)}@example.com>")
        reply = data.get("in_reply_to")
        recipients = tuple(str(item) for item in cast(list[object], data.get("to") or []))
        if kind == "sent":
            return self.fakes.put_sent(
                account,
                message_id=message_id,
                sent_at=when,
                to=recipients or ("kim@example.com",),
                in_reply_to=str(reply) if reply else None,
                conversation_id=str(data.get("conversation_id") or "AAQkAGI2TG93AAA="),
                subject=str(data.get("subject") or "상담 일정"),
            )
        if folder not in self.fakes.folders.get(who, {}):
            self.fakes.put_folder(
                account,
                folder,
                str(data.get("folder_name") or ("Inbox" if folder == INBOX_ID else folder)),
                parent=str(data.get("parent") or ""),
                kind=str(data.get("folder_kind") or ("inbox" if folder == INBOX_ID else ""))
                or None,
            )
        if kind == "dsn":
            return self.fakes.put_dsn(
                account,
                folder,
                received_at=when,
                original_to=recipients or ("nobody@example.net",),
                original_message_id=str(data.get("original_message_id") or "<orig1@example.com>"),
                original_in_reply_to=str(reply) if reply else None,
                failed=recipients or ("nobody@example.net",),
            )
        if kind != "mail":
            raise ValueError(f"kind 는 mail·dsn·sent 중 하나: {kind}")
        extra: dict[str, object] = {}
        pairs = cast(list[list[object]], data.get("headers") or [])
        if pairs:
            extra["headers"] = tuple((str(name), str(value)) for name, value in pairs)
        if data.get("sender_name"):
            extra["sender_name"] = str(data["sender_name"])
        if data.get("conversation_id"):
            extra["conversation_id"] = str(data["conversation_id"])
        return self.fakes.put_mail(
            account,
            folder,
            message_id=message_id,
            received_at=when,
            sender=str(data.get("sender") or "adele.vance@example.com"),
            to=recipients or ("kim@example.com",),
            in_reply_to=str(reply) if reply else None,
            subject=str(data.get("subject") or "RE: 상담 일정"),
            **extra,  # type: ignore[arg-type]
        )

    def expire(self, account: str) -> list[str]:
        """그 계정의 모든 폴더의 이전 delta 시작점을 만료시킨다(410) — 만료시킨 폴더 id."""
        who = self.fakes.accounts[account]
        folders = sorted(self.fakes.folders.get(who, {}))
        for folder in folders:
            self.fakes.expire_delta(account, folder)
        return folders

    def show(self) -> dict[str, object]:
        """계정마다 폴더·스레드·메일 머리(본문 없음), 보낸편지함, 철회된 갱신 토큰이 없는 계정."""
        out: dict[str, object] = {}
        fakes = self.fakes
        for key, who in fakes.accounts.items():
            folders: dict[str, object] = {}
            for folder_id, folder in fakes.folders.get(who, {}).items():
                threads: dict[str, list[dict[str, object]]] = {}
                for row in folder.mails:
                    if "@removed" in row:
                        continue
                    threads.setdefault(str(row["conversationId"]), []).append(_head(row))
                folders[folder_id] = {
                    "name": folder.name,
                    "parent": folder.parent,
                    "kind": folder.kind,
                    "threads": threads,
                }
            out[key] = {
                "address": who.mail or who.upn,
                "provider": self.kinds[key][0],
                "folders": folders,
                "sent": [_head(row) for row in fakes.sentbox.get(who, [])],
                "refreshable": any(owner == who for owner in fakes.refresh.values()),
            }
        return {"accounts": out}


def _now() -> datetime:
    from sandcorp_kit.core.clock import now

    return now().astimezone(UTC)


def _head(row: Mapping[str, object]) -> dict[str, object]:
    sender = cast(Mapping[str, Mapping[str, object]], row.get("from") or {})
    recipients = cast(list[Mapping[str, Mapping[str, object]]], row.get("toRecipients") or [])
    return {
        "id": row.get("id"),
        "message_id": row.get("internetMessageId"),
        "at": row.get("receivedDateTime"),
        "from": sender.get("emailAddress", {}).get("address"),
        "to": [item["emailAddress"]["address"] for item in recipients],
        "subject": row.get("subject"),
    }


# --- 서버 띄우기 ---


def serve(server: FakeServer, host: str, port: int) -> ThreadingHTTPServer:
    """`http.server` 로 감싼다 — 부른 쪽이 `serve_forever()`·`shutdown()`(포트 0 이면 빈 포트)."""

    class Handler(BaseHTTPRequestHandler):
        def _respond(self) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length) if length else b""
            answer = server.handle(
                self.command, self.path, {k: v for k, v in self.headers.items()}, body
            )
            if answer.status == 0:
                self.close_connection = True
                self.connection.close()
                return
            self.send_response(answer.status)
            for name, value in answer.headers.items():
                self.send_header(name, value)
            self.send_header("Content-Length", str(len(answer.body)))
            self.end_headers()
            self.wfile.write(answer.body)

        do_GET = do_POST = _respond

        def log_message(self, format: str, *args: object) -> None:
            return  # 요청 줄에 `code`·`state` 가 실린다 — 찍지 않는다

    return ThreadingHTTPServer((host, port), Handler)


# --- `fake-*` 명령이 쓰는 제어 클라이언트 ---


def control_base() -> str:
    """제어 끝점의 기본 주소 — `ENDPOINTS` 의 `graph`(`<기본 주소>/graph`)에서 뽑는다."""
    graph = conf.endpoint_overrides().get("graph", "")
    if not graph.endswith("/graph"):
        raise KitConfigError(
            "ENDPOINTS 가 가짜 서버 꼴(<기본 주소>/graph …)이 아니다 — --server 로 주소를 준다"
        )
    return graph[: -len("/graph")] + "/" + CONTROL


class Control:
    """가짜 서버의 제어 끝점 — 관문 전송기로 부른다(`OUTBOUND["ALLOW"]` 에 서버 출처)."""

    def __init__(self, base: str | None = None) -> None:
        if not conf.fake_allowed():
            raise KitConfigError(
                "가짜 서버 도구는 DEBUG·DEMO_MODE·ALLOW_FAKE 가 켜진 곳에서만 쓴다"
            )
        self.base = (base or control_base()).rstrip("/")
        origin = parse(self.base).origin
        self._sender = configured(
            "mailbox.fake_server", origins=[origin], limits=Limits.API, network=outbound.network()
        )

    def call(self, method: str, path: str, payload: object = None) -> dict[str, object]:
        url = self.base + path
        if method == "GET":
            reply = self._sender.fetch(url)
        else:
            reply = self._sender.fetch(url, method=method, json={} if payload is None else payload)
        found = reply.json()
        if reply.status != 200 or not isinstance(found, dict):
            detail = found.get("error") if isinstance(found, dict) else ""
            raise KitConfigError(f"가짜 서버가 {reply.status} 로 답했다: {detail}")
        return cast(dict[str, object], found)
