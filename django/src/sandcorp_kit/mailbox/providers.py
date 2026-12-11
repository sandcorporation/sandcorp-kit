"""Slot `mailbox.provider` 의 어댑터 — 공급자 HTTP 한 겹(mailbox.md 「공급자 API 감쌈」).

`http` 는 실제 공급자 주소로, `fake` 는 가짜 주소(`*.example`)로 나간다 — 시험은 그 주소를
`FakeProviders`(`mailbox.testing`)가 `outbound.use_network` 로 받는다. 호출은 모두 관문
(`core.outbound`) 전송기를 거치고 비밀(client secret·접근 토큰)은 그 요청 하나에만 실린다.
부르는 쪽은 `MailboxClient`(`mailbox.client`) 한 곳이다.
"""

from __future__ import annotations

import base64
import binascii
import email
import email.message
import email.policy
import email.utils
import json
import re
import urllib.parse
from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import UTC, datetime
from typing import ClassVar, cast

from sandcorp_kit.core.clock import now
from sandcorp_kit.core.effects import guard_effect
from sandcorp_kit.core.errors import FeatureUnavailable, KitConfigError
from sandcorp_kit.core.ext import AccountRef, Adapter
from sandcorp_kit.core.outbound import (
    FormField,
    Limits,
    OutboundFailed,
    OutboundRefused,
    Reply,
    Target,
    Transmitter,
    configured,
    parse,
)
from sandcorp_kit.mailbox import conf, outbound
from sandcorp_kit.mailbox.provider import (
    FOLDER_COUNT_LIMIT,
    FOLDER_DEPTH_LIMIT,
    FOLDER_KINDS,
    HEADERS_BYTE_LIMIT,
    DeltaChunk,
    DsnReport,
    Folder,
    Message,
    MessageHead,
    Profile,
    ProviderError,
    Tokens,
)

MICROSOFT = "microsoft"
GOOGLE = "google"
_GOOGLE_ISSUERS = frozenset({"https://accounts.google.com", "accounts.google.com"})
_ERROR_CODE = re.compile(r"^[A-Za-z0-9_]{1,64}$")
_DEFAULT_EXPIRES = 3600

_ENDPOINTS: Mapping[str, str] = {
    "ms_login": "https://login.microsoftonline.com",
    "graph": "https://graph.microsoft.com",
    "google_authorize": "https://accounts.google.com",
    "google_oauth": "https://oauth2.googleapis.com",
    "gmail": "https://gmail.googleapis.com",
}
# 가짜 주소 — 실제 공급자로 나가지 않는다(시험은 `FakeProviders` 가 받는다).
_FAKE_ENDPOINTS: Mapping[str, str] = {
    "ms_login": "https://login.fake-microsoft.example",
    "graph": "https://graph.fake-microsoft.example",
    "google_authorize": "https://accounts.fake-google.example",
    "google_oauth": "https://oauth2.fake-google.example",
    "gmail": "https://gmail.fake-google.example",
}
_FAKE_OPTIONS: Mapping[str, object] = {
    "MICROSOFT_CLIENT_ID": "00000000-0000-0000-0000-000000000001",
    "MICROSOFT_CLIENT_SECRET": "fake-client-secret",
    "GOOGLE_CLIENT_ID": "000000000001-fake.apps.googleusercontent.example",
    "GOOGLE_CLIENT_SECRET": "fake-google-client-secret",
}
_TOKEN_PATH = "/organizations/oauth2/v2.0/token"
_AUTHORIZE_PATH = "/organizations/oauth2/v2.0/authorize"
_ME_PATH = "/v1.0/me"
_SEND_PATH = "/v1.0/me/sendMail"
_CONSENT_PATH = "/organizations/v2.0/adminconsent"
_GRAPH_DEFAULT_SCOPE = "https://graph.microsoft.com/.default"
_GOOGLE_AUTHORIZE_PATH = "/o/oauth2/v2/auth"
_GOOGLE_TOKEN_PATH = "/token"
_GMAIL_SEND_PATH = "/gmail/v1/users/me/messages/send"
_GOOGLE_REVOKE_PATH = "/revoke"
_FOLDERS_PATH = "/v1.0/me/mailFolders"
_MESSAGES_PATH = "/v1.0/me/messages"
# delta 시작(`mailFolders/<id>/messages/delta`)과 Graph 가 돌려주는 이어받기·시작점 주소
# (`mailFolders('<id>')/messages/delta?$skiptoken=…`)의 경로 — 이 꼴만 받는다.
_DELTA_PATH = re.compile(r"^/v1\.0/me/mailFolders(?:/[^/()']+|\('[^/()']+'\))/messages/delta$")
_FOLDERS_LINK = re.compile(r"^/v1\.0/me/mailFolders(?:(?:/[^/()']+|\('[^/()']+'\))/childFolders)?$")
# 받은편지함·보낸편지함 찾기 — 폴더 이름표(well-known name)와 그 목록의 이어받기 주소.
_INBOX_MESSAGES = f"{_FOLDERS_PATH}/inbox/messages"
_SENT_MESSAGES = f"{_FOLDERS_PATH}/sentitems/messages"
_SEARCH_LINK = re.compile(r"^/v1\.0/me/mailFolders/(?:inbox|sentitems)/messages$")
# 찾기 한 번이 따라가는 쪽 수의 상한(시각 창 안의 메일은 이만큼이면 충분하다).
_SEARCH_PAGES = 20
# 쪽 하나가 `internetMessageHeaders` 까지 실어 오므로 한 쪽을 작게 둔다(머리가 수십 KB 일 수 있다).
_PAGE_SIZE = 50
_PREFER = f"odata.maxpagesize={_PAGE_SIZE}"
_HEAD_FIELDS = (
    "id,internetMessageId,conversationId,from,toRecipients,ccRecipients,bccRecipients,"
    "receivedDateTime,internetMessageHeaders"
)
# 읽기 응답(쪽·`$value` 원문)의 본문 상한 — `Limits.API`(1MB)는 머리가 큰 쪽 하나로 넘기 쉽고,
# 넘으면 `too_large` 가 `Transient` 로 바뀌어 같은 쪽에서 영원히 막힌다.
_READ_LIMITS = Limits(3.0, 30.0, 16 * 1024 * 1024, 0)
# Microsoft 토큰 끝점이 `error_codes` 로 알리는 동의 철회.
_CONSENT_REVOKED = 65001


class HttpProvider(Adapter):
    name: ClassVar[str] = "http"
    fake: ClassVar[bool] = False
    # 공급자마다 키가 달라(Google 만 쓰는 곳은 Microsoft 키가 없다) 쓰는 순간 `_key` 가 본다.
    required_options: ClassVar[frozenset[str]] = frozenset()
    endpoints: ClassVar[Mapping[str, str]] = _ENDPOINTS

    # --- 공통 ---

    def _require(self, provider: str) -> None:
        if provider not in (MICROSOFT, GOOGLE):
            raise FeatureUnavailable(f"공급자 {provider!r} 는 아직 지원하지 않는다")

    def configured_providers(self) -> frozenset[str]:
        """키 쌍(ID·secret)이 둘 다 있는 공급자만 — 반쪽·없음은 빠진다."""
        return frozenset(
            name
            for name, prefix in ((GOOGLE, "GOOGLE"), (MICROSOFT, "MICROSOFT"))
            if self.option(f"{prefix}_CLIENT_ID") and self.option(f"{prefix}_CLIENT_SECRET")
        )

    def _key(self, name: str) -> str:
        value = self.option(name)
        if not value:
            raise KitConfigError(f"메일함 공급자 키 {name} 가 없다")
        return value

    def _base(self, name: str) -> str:
        """공급자 주소 — 검토 환경이 `ENDPOINTS` 로 바꿨으면 그것(`conf.endpoint`)."""
        return conf.endpoint(name, self.endpoints[name]).rstrip("/")

    def _sender(
        self,
        name: str,
        method: str,
        path: str,
        *,
        form_secret: tuple[str, str] | None = None,
        bearer: bool = False,
        limits: Limits = Limits.API,
    ) -> tuple[Transmitter, str]:
        """이 요청 하나(정확한 메서드·경로)에만 비밀을 싣는 전송기와 URL."""
        base = self._base(name)
        parsed = parse(base)
        origin = parsed.origin
        # `ENDPOINTS` 주소가 경로를 가지면(가짜 서버 `<기본>/graph`) 비밀 경로도 거기서 시작한다
        target = Target(origin, method, parsed.path.rstrip("/") + path)
        sender = configured(
            f"mailbox.{name}",
            origins=[origin],
            limits=limits,
            credentials=[FormField(form_secret[0], form_secret[1], to=target)]
            if form_secret
            else [],
            bearer_to=[target] if bearer else [],
            network=outbound.network(),
        )
        return sender, base + path

    def _fetch(
        self,
        sender: Transmitter,
        url: str,
        *,
        method: str = "GET",
        form: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
        body: bytes | None = None,
        bearer: str | None = None,
    ) -> Reply:
        guard_effect("메일함 공급자 호출")
        try:
            return sender.fetch(
                url, method=method, form=form, headers=headers, body=body, bearer=bearer
            )
        except OutboundRefused as error:
            raise KitConfigError(f"공급자 호출을 관문이 거부했다: {error.reason}") from error

    @staticmethod
    def _failure(reply: Reply) -> ProviderError:
        """오류 응답 → 상태와 짧은 오류 코드만(본문은 버린다).

        코드는 토큰 끝점의 `error`(문자열, Microsoft 동의 철회는 `error_codes` 의 65001 →
        `AADSTS65001`), Google API 의 `error.errors[0].reason`, Graph 의 `error.code`."""
        code = ""
        try:
            payload = reply.json()
        except Exception:  # JSON 이 아닌 오류 본문은 코드 없이 상태만
            payload = None
        if isinstance(payload, dict):
            code = _short_code(payload.get("error"))
            codes = payload.get("error_codes")
            if isinstance(codes, list) and _CONSENT_REVOKED in codes:
                code = "AADSTS65001"
        retry = reply.headers.get("retry-after", "")
        return ProviderError(reply.status, code, int(retry) if retry.isdigit() else None)

    def _tokens(self, reply: Reply) -> Tokens:
        if reply.status != 200:
            raise self._failure(reply)
        payload = reply.json()
        if not isinstance(payload, dict) or not isinstance(payload.get("access_token"), str):
            raise ProviderError(reply.status, "invalid_response")
        expires = payload.get("expires_in")
        scope = payload.get("scope")
        return Tokens(
            access_token=cast(str, payload["access_token"]),
            refresh_token=str(payload.get("refresh_token") or ""),
            expires_in=expires if isinstance(expires, int) else _DEFAULT_EXPIRES,
            scopes=tuple(scope.split()) if isinstance(scope, str) else (),
            id_token=str(payload.get("id_token") or ""),
        )

    def _token_call(self, provider: str, form: Mapping[str, str]) -> Tokens:
        if provider == GOOGLE:
            endpoint, path, prefix = "google_oauth", _GOOGLE_TOKEN_PATH, "GOOGLE"
        else:
            endpoint, path, prefix = "ms_login", _TOKEN_PATH, "MICROSOFT"
        sender, url = self._sender(
            endpoint,
            "POST",
            path,
            form_secret=("client_secret", self._key(f"{prefix}_CLIENT_SECRET")),
        )
        reply = self._fetch(
            sender,
            url,
            method="POST",
            form={"client_id": self._key(f"{prefix}_CLIENT_ID"), **form},
        )
        return self._tokens(reply)

    # --- Slot 인터페이스 ---

    def authorize_url(
        self, provider: str, *, redirect_uri: str, state: str, scopes: Sequence[str]
    ) -> str:
        self._require(provider)
        google = provider == GOOGLE
        query = urllib.parse.urlencode(
            {
                "client_id": self._key("GOOGLE_CLIENT_ID" if google else "MICROSOFT_CLIENT_ID"),
                "response_type": "code",
                "redirect_uri": redirect_uri,
                "scope": " ".join(scopes),
                "state": state,
                # Google 은 갱신 토큰을 받으려면 offline + 매번 동의 화면이 필요하다.
                **({"access_type": "offline", "prompt": "consent"} if google else {}),
                **({} if google else {"response_mode": "query"}),
            }
        )
        if google:
            return f"{self._base('google_authorize')}{_GOOGLE_AUTHORIZE_PATH}?{query}"
        return f"{self._base('ms_login')}{_AUTHORIZE_PATH}?{query}"

    def admin_consent_url(self, provider: str, *, redirect_uri: str) -> str:
        """Microsoft 관리자 동의 주소 — 끝나면 `redirect_uri`(앱 화면)로 돌아온다."""
        if provider != MICROSOFT:
            raise FeatureUnavailable(f"공급자 {provider!r} 에는 관리자 동의 주소가 없다")
        query = urllib.parse.urlencode(
            {
                "client_id": self._key("MICROSOFT_CLIENT_ID"),
                "scope": _GRAPH_DEFAULT_SCOPE,
                "redirect_uri": redirect_uri,
            }
        )
        return f"{self._base('ms_login')}{_CONSENT_PATH}?{query}"

    def exchange_code(self, provider: str, *, code: str, redirect_uri: str) -> Tokens:
        self._require(provider)
        return self._token_call(
            provider,
            {"grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri},
        )

    def refresh(self, provider: str, *, refresh_token: str, scopes: Sequence[str]) -> Tokens:
        self._require(provider)
        form = {"grant_type": "refresh_token", "refresh_token": refresh_token}
        if provider == MICROSOFT:  # Google 은 범위를 다시 받지 않는다
            form["scope"] = " ".join(scopes)
        return self._token_call(provider, form)

    def profile(self, provider: str, tokens: Tokens) -> Profile:
        self._require(provider)
        if provider == GOOGLE:
            return self._google_profile(tokens)
        sender, url = self._sender("graph", "GET", _ME_PATH, bearer=True)
        reply = self._fetch(
            sender, url + "?$select=id,mail,userPrincipalName", bearer=tokens.access_token
        )
        if reply.status != 200:
            raise self._failure(reply)
        payload = reply.json()
        if not isinstance(payload, dict):
            raise ProviderError(reply.status, "invalid_response")
        account_id = payload.get("id")
        address = payload.get("mail") or payload.get("userPrincipalName")
        if not isinstance(account_id, str) or not account_id or not isinstance(address, str):
            raise ProviderError(reply.status, "invalid_response")
        return Profile(account_id=account_id, address=address)

    def _google_profile(self, tokens: Tokens) -> Profile:
        """ID 토큰 `sub`·`email`. 토큰 끝점에서 직접 받은 것만 쓰므로(OpenID Connect Core 3.1.3.7
        — TLS 서버 검증으로 갈음) 서명은 보지 않고 `iss`·`aud`(우리 client id)·`exp` 는 본다."""
        claims = _id_token_claims(tokens.id_token)
        issuer, audience, expires = claims.get("iss"), claims.get("aud"), claims.get("exp")
        client_id = self._key("GOOGLE_CLIENT_ID")
        audiences = audience if isinstance(audience, list) else [audience]
        if (
            issuer not in _GOOGLE_ISSUERS
            or client_id not in audiences
            or isinstance(expires, bool)
            or not isinstance(expires, int | float)
            or expires <= now().timestamp()
        ):
            raise ProviderError(200, "invalid_id_token")
        account_id, address = claims.get("sub"), claims.get("email")
        if not isinstance(account_id, str) or not isinstance(address, str):
            raise ProviderError(200, "invalid_id_token")
        if not account_id or not address:
            raise ProviderError(200, "invalid_id_token")
        return Profile(account_id=account_id, address=address)

    def send_mime(
        self, provider: str, *, access_token: str, mime: bytes, reply_to: str | None = None
    ) -> str | None:
        """Graph `sendMail`(MIME Base64, 202) / Gmail `messages.send`(`raw` base64url, 200 `id`).

        `reply_to`(받은 메시지의 Graph id)가 있으면 Graph `messages/{id}/reply`(MIME, 202) —
        Gmail 은 답장 끝점이 없고 MIME 의 `In-Reply-To` 로 이어지므로 `reply_to` 를 쓰지 않는다."""
        self._require(provider)
        if provider == GOOGLE:
            return self._gmail_send(access_token, mime)
        path = (
            _SEND_PATH
            if not reply_to
            else f"{_MESSAGES_PATH}/{urllib.parse.quote(reply_to, safe='')}/reply"
        )
        sender, url = self._sender("graph", "POST", path, bearer=True)
        reply = self._fetch(
            sender,
            url,
            method="POST",
            headers={"Content-Type": "text/plain"},
            body=base64.b64encode(mime),
            bearer=access_token,
        )
        if reply.status != 202:
            raise self._failure(reply)
        return None  # Graph 는 보낸 메일의 id 를 주지 않는다

    def revoke(self, provider: str, *, token: str) -> None:
        """Google 철회(`oauth2/revoke`) — 갱신 토큰을 철회하면 딸린 접근 토큰도 무효다.
        Microsoft 는 앱 단위 철회 API 가 없어 부르지 않는다."""
        if provider != GOOGLE:
            raise FeatureUnavailable(f"공급자 {provider!r} 에는 철회 호출이 없다")
        sender, url = self._sender("google_oauth", "POST", _GOOGLE_REVOKE_PATH)
        reply = self._fetch(sender, url, method="POST", form={"token": token})
        if reply.status != 200:
            raise self._failure(reply)

    # --- 읽기(Graph, `Mail.Read`) ---

    def _graph_get(
        self, access_token: str, path: str, raw_query: str, *, prefer: str = ""
    ) -> Mapping[str, object]:
        """Graph GET 하나 — `path` 에만 접근 토큰을 싣는다. `raw_query` 는 `?` 를 뺀 질의."""
        sender, url = self._sender("graph", "GET", path, bearer=True, limits=_READ_LIMITS)
        reply = self._fetch(
            sender,
            url + (f"?{raw_query}" if raw_query else ""),
            headers={"Prefer": prefer} if prefer else None,
            bearer=access_token,
        )
        if reply.status != 200:
            raise self._failure(reply)
        payload = reply.json()
        if not isinstance(payload, dict):
            raise ProviderError(reply.status, "invalid_response")
        return cast(Mapping[str, object], payload)

    def _follow(
        self, access_token: str, link: str, allowed: re.Pattern[str], *, prefer: str = ""
    ) -> Mapping[str, object]:
        """Graph 가 준 이어받기·시작점 주소를 따른다 — 같은 출처에 `allowed` 경로만(그 밖은
        `invalid_cursor`). 접근 토큰은 그 경로 하나에만 실린다."""
        parts = urllib.parse.urlsplit(link)
        base = self._base("graph")
        # `ENDPOINTS` 가 경로를 가질 수 있어(가짜 서버 `<기본>/graph`) 경로는 기본 주소 뒤부터 본다
        path = parts.path[len(urllib.parse.urlsplit(base).path) :]
        if not link.startswith(base + "/") or not allowed.match(path):
            raise ProviderError(400, "invalid_cursor")
        return self._graph_get(access_token, path, parts.query, prefer=prefer)

    def _require_read(self, provider: str) -> None:
        if provider != MICROSOFT:
            raise FeatureUnavailable(f"공급자 {provider!r} 는 읽기를 지원하지 않는다")

    def list_folders(self, provider: str, *, access_token: str) -> list[Folder]:
        """폴더 트리 전체 — 종류 여섯을 잘 알려진 이름으로 한 번씩 조회(`mailFolders/<이름>`, 404
        `ErrorItemNotFound` 면 그 종류의 폴더가 없다)해 id 를 얻고, `me/mailFolders` 의 최상위를
        `@odata.nextLink` 끝까지 읽은 뒤 `childFolderCount` 가 있는 폴더마다 `<id>/childFolders` 를
        끝까지 읽는다(앞서 순서대로). 깊이 `FOLDER_DEPTH_LIMIT` 이면 그 폴더 아래는 읽지 않고,
        모두 `FOLDER_COUNT_LIMIT` 개에 닿으면 더 담지도 쪽을 이어받지도 않고 멈춘다 — 둘 다
        내려가지 못한 폴더(멈춘 층의 부모, 최상위면 그 층의 마지막 폴더)는 `truncated=True`."""
        self._require_read(provider)
        kinds: dict[str, str] = {}
        for kind in FOLDER_KINDS:
            try:
                payload = self._graph_get(
                    access_token, f"{_FOLDERS_PATH}/{kind}", _query({"$select": "id"})
                )
            except ProviderError as error:
                if error.status == 404 and error.error == "ErrorItemNotFound":
                    continue
                raise
            known = payload.get("id")
            if isinstance(known, str):
                kinds.setdefault(known, kind)
        folders: list[Folder] = []
        self._walk_folders(access_token, _FOLDERS_PATH, (), 1, kinds, folders)
        return folders

    def _walk_folders(
        self,
        access_token: str,
        path: str,
        above: tuple[str, ...],
        depth: int,
        kinds: Mapping[str, str],
        out: list[Folder],
        owner: int | None = None,
    ) -> None:
        """한 층(`path`)의 폴더들을 `out` 에 담는다. 개수 한도에 닿거나 같은 `@odata.nextLink` 가
        되풀이되면 거기서 멈추고 `owner`(이 층의 부모 — 최상위면 이 층의 마지막 폴더)를
        `truncated` 로 바꾼다."""
        payload = self._graph_get(
            access_token,
            path,
            _query(
                {
                    "$top": str(_PAGE_SIZE),
                    "$select": "id,displayName,parentFolderId,childFolderCount",
                }
            ),
        )
        seen: set[str] = set()
        cut = False
        last = -1  # 이 층에서 마지막으로 담은 폴더
        while not cut:
            for row in _rows(payload):
                folder_id, name = row.get("id"), row.get("displayName")
                if not isinstance(folder_id, str) or not isinstance(name, str):
                    continue
                parent = row.get("parentFolderId")
                count = row.get("childFolderCount")
                has_children = isinstance(count, int) and count > 0
                if len(out) >= FOLDER_COUNT_LIMIT:
                    cut = True
                    break
                descend = (
                    has_children
                    and depth < FOLDER_DEPTH_LIMIT
                    and len(out) + 1 < FOLDER_COUNT_LIMIT
                )
                here = (*above, name)
                index = last = len(out)
                out.append(
                    Folder(
                        folder_id,
                        name,
                        parent if isinstance(parent, str) else "",
                        here,
                        kinds.get(folder_id),
                        truncated=has_children and not descend,
                    )
                )
                if descend:
                    quoted = urllib.parse.quote(folder_id, safe="")
                    self._walk_folders(
                        access_token, f"{_FOLDERS_PATH}/{quoted}/childFolders", here, depth + 1,
                        kinds, out, index,
                    )  # fmt: skip
            if cut:
                break
            link = payload.get("@odata.nextLink")
            if not isinstance(link, str) or not link:
                return
            if link in seen:  # 같은 주소를 되돌리는 공급자 — 끝나지 않으니 여기서 멈춘다
                cut = True
                break
            seen.add(link)
            payload = self._follow(access_token, link, _FOLDERS_LINK)
        marked = last if owner is None else owner
        if marked >= 0:
            out[marked] = replace(out[marked], truncated=True)

    def delta_page(
        self,
        provider: str,
        *,
        access_token: str,
        folder: str,
        link: str | None,
        since: datetime | None,
    ) -> DeltaChunk:
        """폴더 `messages/delta` 한 쪽. `link` 가 있으면 그 주소(이어받기·시작점)를, 없으면
        `since` 부터(`receivedDateTime ge`) 새 delta 를 연다. 시작점이 만료됐으면 410
        (`ProviderError.status`) 이다."""
        self._require_read(provider)
        if link:
            payload = self._follow(access_token, link, _DELTA_PATH, prefer=_PREFER)
        else:
            if since is None:
                raise ProviderError(400, "invalid_cursor")
            path = f"{_FOLDERS_PATH}/{urllib.parse.quote(folder, safe='')}/messages/delta"
            payload = self._graph_get(
                access_token,
                path,
                _query({"$select": _HEAD_FIELDS, "$filter": f"receivedDateTime ge {_iso(since)}"}),
                prefer=_PREFER,
            )
        items = tuple(
            head
            for row in _rows(payload)
            if "@removed" not in row and (head := _head(row)) is not None
        )
        next_link, delta_link = payload.get("@odata.nextLink"), payload.get("@odata.deltaLink")
        return DeltaChunk(
            items,
            next_link if isinstance(next_link, str) else "",
            delta_link if isinstance(delta_link, str) else "",
        )

    def _search(
        self,
        access_token: str,
        path: str,
        field: str,
        since: datetime,
        until: datetime | None,
        *,
        max_pages: int | None = None,
    ) -> list[Mapping[str, object]]:
        """폴더 메일 목록을 시각 창(`field ge since [and le until]`) 안에서 끝까지 — 머리 칸만.
        `max_pages` 를 주면 그 쪽 수를 넘길 때 `too_many_pages`(없으면 끝까지)."""
        window = f"{field} ge {_iso(since)}"
        if until is not None:
            window += f" and {field} le {_iso(until)}"
        payload = self._graph_get(
            access_token,
            path,
            _query(
                {
                    "$select": _HEAD_FIELDS,
                    "$filter": window,
                    "$orderby": f"{field} desc",
                    "$top": str(_PAGE_SIZE),
                }
            ),
        )
        rows: list[Mapping[str, object]] = []
        pages = 0
        while True:
            rows.extend(_rows(payload))
            link = payload.get("@odata.nextLink")
            if not isinstance(link, str) or not link:
                return rows
            pages += 1
            if max_pages is not None and pages >= max_pages:
                raise ProviderError(200, "too_many_pages")
            payload = self._follow(access_token, link, _SEARCH_LINK)

    def find_dsn(self, provider: str, *, access_token: str, since: datetime) -> list[DsnReport]:
        """받은편지함에서 `since` 뒤에 온 배달 실패 보고(`Content-Type: multipart/report;
        report-type=delivery-status`)를 골라 그 원문(`$value`)에서 원 메일 머리를 뽑는다."""
        self._require_read(provider)
        reports: list[DsnReport] = []
        # 끝까지 이어받는다(쪽 상한은 `find_sent` 만)
        for row in self._search(access_token, _INBOX_MESSAGES, "receivedDateTime", since, None):
            if not _is_dsn(_header(row, "content-type")):
                continue
            head = _head(row)
            if head is None:
                continue
            try:
                raw = self._graph_raw(
                    access_token,
                    f"{_MESSAGES_PATH}/{urllib.parse.quote(head.id, safe='')}/$value",
                )
            except OutboundFailed as failed:
                if failed.reason == "too_large":  # 원문이 너무 크다 — 그 보고만 건너뛴다
                    continue
                raise
            report = _read_dsn(head, raw)
            if report is not None:
                reports.append(report)
        return reports

    def find_sent(
        self, provider: str, *, access_token: str, since: datetime, until: datetime
    ) -> list[MessageHead]:
        """보낸편지함에서 `sentDateTime` 이 `since`~`until` 인 메일의 머리 — 거르기는 부르는 쪽."""
        self._require_read(provider)
        rows = self._search(
            access_token, _SENT_MESSAGES, "sentDateTime", since, until, max_pages=_SEARCH_PAGES
        )
        return [head for row in rows if (head := _head(row)) is not None]

    def _graph_raw(self, access_token: str, path: str) -> bytes:
        """Graph GET 의 원본 바이트(`$value` — MIME 원문)."""
        sender, url = self._sender("graph", "GET", path, bearer=True, limits=_READ_LIMITS)
        reply = self._fetch(sender, url, bearer=access_token)
        if reply.status != 200:
            raise self._failure(reply)
        return reply.body

    def get_message(self, provider: str, *, access_token: str, message_id: str) -> Message:
        self._require_read(provider)
        path = f"{_MESSAGES_PATH}/{urllib.parse.quote(message_id, safe='')}"
        row = self._graph_get(
            access_token, path, _query({"$select": f"{_HEAD_FIELDS},subject,body"})
        )
        head = _head(row)
        body = row.get("body")
        if head is None or not isinstance(body, dict):
            raise ProviderError(200, "invalid_response")
        subject, content = row.get("subject"), body.get("content")
        kind = body.get("contentType")
        return Message(
            head,
            subject if isinstance(subject, str) else "",
            "html" if str(kind).lower() == "html" else "text",
            content if isinstance(content, str) else "",
        )

    def _gmail_send(self, access_token: str, mime: bytes) -> str | None:
        sender, url = self._sender("gmail", "POST", _GMAIL_SEND_PATH, bearer=True)
        raw = base64.urlsafe_b64encode(mime).decode().rstrip("=")
        reply = self._fetch(
            sender,
            url,
            method="POST",
            headers={"Content-Type": "application/json"},
            body=json.dumps({"raw": raw}).encode(),
            bearer=access_token,
        )
        if reply.status != 200:
            raise self._failure(reply)
        try:  # 보내진 뒤다 — 응답을 못 읽었다고 예외를 올리면 다시 보내게 된다
            payload = reply.json()
        except OutboundFailed:  # 200 을 받았으니 보내졌다 — id 만 모른다
            return None
        found = payload.get("id") if isinstance(payload, dict) else None
        return found if isinstance(found, str) and found else None


def _query(query: Mapping[str, str]) -> str:
    """OData 질의(`?` 없이) — `$`·`,` 는 그대로 둔다."""
    return urllib.parse.urlencode(query, quote_via=urllib.parse.quote, safe="$,")


def _iso(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _rows(payload: Mapping[str, object]) -> list[Mapping[str, object]]:
    value = payload.get("value")
    if not isinstance(value, list):
        raise ProviderError(200, "invalid_response")
    return [row for row in value if isinstance(row, dict)]


def _address(found: object) -> str:
    box = found.get("emailAddress") if isinstance(found, dict) else None
    address = box.get("address") if isinstance(box, dict) else None
    return address if isinstance(address, str) else ""


def _header(row: Mapping[str, object], name: str) -> str:
    """`internetMessageHeaders` 에서 그 이름(소문자 비교)의 값 — 없으면 빈 문자열."""
    headers = row.get("internetMessageHeaders")
    found = ""
    for header in headers if isinstance(headers, list) else []:
        if isinstance(header, dict) and str(header.get("name", "")).lower() == name:
            found = str(header.get("value") or "")
    return found


def _is_dsn(content_type: str) -> bool:
    params = [
        part.strip().lower().replace(" ", "").replace('"', "") for part in content_type.split(";")
    ]
    return params[0] == "multipart/report" and "report-type=delivery-status" in params[1:]


def _addresses(values: list[str]) -> tuple[str, ...]:
    return tuple(address for _, address in email.utils.getaddresses(values) if address)


def _read_dsn(head: MessageHead, raw: bytes) -> DsnReport | None:
    """배달 실패 보고의 MIME 원문 → 원 메일 머리. 원 메일은 `message/rfc822`(전체) 또는
    `text/rfc822-headers`(머리만) 부분에 있다. 원 머리를 못 찾으면 `None`."""
    message = email.message_from_bytes(raw, policy=email.policy.default)
    if not _is_dsn(message.get("Content-Type", "")):
        return None
    original: email.message.Message | None = None
    failed: list[str] = []
    for part in message.walk():
        kind = part.get_content_type()
        if kind == "message/delivery-status":
            for block in part.get_payload():
                if isinstance(block, email.message.Message):
                    failed.extend(
                        value.partition(";")[2].strip() or value.strip()
                        for value in block.get_all("Final-Recipient", [])
                    )
        elif kind == "message/rfc822" and original is None:
            inner = part.get_payload()
            if isinstance(inner, list) and inner and isinstance(inner[0], email.message.Message):
                original = inner[0]
        elif kind == "text/rfc822-headers" and original is None:
            text = part.get_payload(decode=True)
            if isinstance(text, bytes):
                original = email.message_from_bytes(text, policy=email.policy.default)
    if original is None:
        return None
    return DsnReport(
        id=head.id,
        received_at=head.received_at,
        original_message_id=str(original.get("Message-ID", "")).strip(),
        original_in_reply_to=str(original.get("In-Reply-To", "")).strip(),
        original_to=_addresses(
            [str(v) for v in [*original.get_all("To", []), *original.get_all("Cc", [])]]
        ),
        failed=tuple(address for address in failed if address),
    )


def _recipients(found: object) -> tuple[str, ...]:
    return tuple(_address(item) for item in found) if isinstance(found, list) else ()


def _sender_name(found: object) -> str:
    box = found.get("emailAddress") if isinstance(found, dict) else None
    name = box.get("name") if isinstance(box, dict) else None
    return name if isinstance(name, str) else ""


def _all_headers(row: Mapping[str, object]) -> tuple[tuple[tuple[str, str], ...], bool]:
    """`internetMessageHeaders` 원문(이름·값, 순서·중복 유지) — 상한을 넘기면 앞쪽만 +`True`."""
    found = row.get("internetMessageHeaders")
    kept: list[tuple[str, str]] = []
    used = 0
    for header in found if isinstance(found, list) else []:
        if not isinstance(header, dict):
            continue
        name, value = str(header.get("name") or ""), str(header.get("value") or "")
        if not name:
            continue
        used += len(name.encode()) + len(value.encode())
        if used > HEADERS_BYTE_LIMIT:
            return tuple(kept), True
        kept.append((name, value))
    return tuple(kept), False


def _head(row: Mapping[str, object]) -> MessageHead | None:
    """Graph 메시지 → 머리. `id` 가 없으면 버린다."""
    message_id = row.get("id")
    if not isinstance(message_id, str) or not message_id:
        return None
    in_reply_to = _header(row, "in-reply-to")
    headers, cut = _all_headers(row)
    received = row.get("receivedDateTime")
    internet, conversation = row.get("internetMessageId"), row.get("conversationId")
    return MessageHead(
        id=message_id,
        message_id=internet if isinstance(internet, str) else "",
        conversation_id=conversation if isinstance(conversation, str) else "",
        sender=_address(row.get("from")),
        to=_recipients(row.get("toRecipients")),
        cc=_recipients(row.get("ccRecipients")),
        bcc=_recipients(row.get("bccRecipients")),
        in_reply_to=in_reply_to,
        received_at=(
            datetime.fromisoformat(received) if isinstance(received, str) and received else None
        ),
        sender_name=_sender_name(row.get("from")),
        headers=headers,
        headers_truncated=cut,
    )


def _short_code(found: object) -> str:
    """오류 코드 후보 → 짧은 코드(`invalid_grant`·`rateLimitExceeded`…), 아니면 빈 문자열.

    문자열(토큰 끝점) 또는 Google API 의 `{"errors": [{"reason"}]}` 꼴. 메시지는 안 읽는다."""
    if isinstance(found, dict):
        errors = found.get("errors")
        reason = errors[0].get("reason") if isinstance(errors, list) and errors else None
        found = reason if isinstance(reason, str) else (found.get("status") or found.get("code"))
    return found if isinstance(found, str) and _ERROR_CODE.match(found) else ""


def _id_token_claims(id_token: str) -> dict[str, object]:
    """JWT 가운데 조각(주장들) — 서명은 보지 않는다. 틀에 안 맞으면 `invalid_id_token`."""
    parts = id_token.split(".")
    if len(parts) != 3:
        raise ProviderError(200, "invalid_id_token")
    try:
        payload = json.loads(base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4)))
    except (binascii.Error, ValueError):
        raise ProviderError(200, "invalid_id_token") from None
    if not isinstance(payload, dict):
        raise ProviderError(200, "invalid_id_token")
    return cast(dict[str, object], payload)


class FakeProvider(HttpProvider):
    name: ClassVar[str] = "fake"
    fake: ClassVar[bool] = True
    required_options: ClassVar[frozenset[str]] = frozenset()
    endpoints: ClassVar[Mapping[str, str]] = _FAKE_ENDPOINTS

    def __init__(self, options: Mapping[str, object], *, account: AccountRef) -> None:
        super().__init__({**_FAKE_OPTIONS, **options}, account=account)
