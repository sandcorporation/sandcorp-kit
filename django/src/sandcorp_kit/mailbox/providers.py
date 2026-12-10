"""Slot `mailbox.provider` 의 어댑터 — 공급자 HTTP 한 겹(mailbox.md 「공급자 API 감쌈」).

`http` 는 실제 공급자 주소로, `fake` 는 가짜 주소(`*.example`)로 나간다 — 시험은 그 주소를
`FakeProviders`(`mailbox.testing`)가 `outbound.use_network` 로 받는다. 호출은 모두 관문
(`core.outbound`) 전송기를 거치고 비밀(client secret·접근 토큰)은 그 요청 하나에만 실린다.
부르는 쪽은 `MailboxClient`(`mailbox.client`) 한 곳이다.
"""

from __future__ import annotations

import base64
import re
import urllib.parse
from collections.abc import Mapping, Sequence
from typing import ClassVar, cast

from sandcorp_kit.core.effects import guard_effect
from sandcorp_kit.core.errors import FeatureUnavailable, KitConfigError
from sandcorp_kit.core.ext import AccountRef, Adapter
from sandcorp_kit.core.outbound import (
    FormField,
    Limits,
    OutboundRefused,
    Reply,
    Target,
    Transmitter,
    configured,
    parse,
)
from sandcorp_kit.mailbox import outbound
from sandcorp_kit.mailbox.provider import Profile, ProviderError, Tokens

MICROSOFT = "microsoft"
_ERROR_CODE = re.compile(r"^[A-Za-z_]{1,64}$")
_DEFAULT_EXPIRES = 3600

_ENDPOINTS: Mapping[str, str] = {
    "ms_login": "https://login.microsoftonline.com",
    "graph": "https://graph.microsoft.com",
}
# 가짜 주소 — 실제 공급자로 나가지 않는다(시험은 `FakeProviders` 가 받는다).
_FAKE_ENDPOINTS: Mapping[str, str] = {
    "ms_login": "https://login.fake-microsoft.example",
    "graph": "https://graph.fake-microsoft.example",
}
_FAKE_OPTIONS: Mapping[str, object] = {
    "MICROSOFT_CLIENT_ID": "00000000-0000-0000-0000-000000000001",
    "MICROSOFT_CLIENT_SECRET": "fake-client-secret",
}
_TOKEN_PATH = "/organizations/oauth2/v2.0/token"
_AUTHORIZE_PATH = "/organizations/oauth2/v2.0/authorize"
_ME_PATH = "/v1.0/me"
_SEND_PATH = "/v1.0/me/sendMail"


class HttpProvider(Adapter):
    name: ClassVar[str] = "http"
    fake: ClassVar[bool] = False
    required_options: ClassVar[frozenset[str]] = frozenset(
        {"MICROSOFT_CLIENT_ID", "MICROSOFT_CLIENT_SECRET"}
    )
    endpoints: ClassVar[Mapping[str, str]] = _ENDPOINTS

    # --- 공통 ---

    def _require(self, provider: str) -> None:
        if provider != MICROSOFT:
            raise FeatureUnavailable(f"공급자 {provider!r} 는 아직 지원하지 않는다")

    def _base(self, name: str) -> str:
        return self.endpoints[name].rstrip("/")

    def _sender(
        self,
        name: str,
        method: str,
        path: str,
        *,
        form_secret: tuple[str, str] | None = None,
        bearer: bool = False,
    ) -> tuple[Transmitter, str]:
        """이 요청 하나(정확한 메서드·경로)에만 비밀을 싣는 전송기와 URL."""
        base = self._base(name)
        origin = parse(base).origin
        target = Target(origin, method, path)
        sender = configured(
            f"mailbox.{name}",
            origins=[origin],
            limits=Limits.API,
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
        """오류 응답 → 상태와 짧은 오류 코드만(본문은 버린다)."""
        code = ""
        try:
            payload = reply.json()
        except Exception:  # JSON 이 아닌 오류 본문은 코드 없이 상태만
            payload = None
        if isinstance(payload, dict):
            found = payload.get("error")
            if isinstance(found, str) and _ERROR_CODE.match(found):
                code = found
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

    def _token_call(self, form: Mapping[str, str]) -> Tokens:
        secret = self.option("MICROSOFT_CLIENT_SECRET")
        sender, url = self._sender(
            "ms_login", "POST", _TOKEN_PATH, form_secret=("client_secret", secret)
        )
        reply = self._fetch(
            sender,
            url,
            method="POST",
            form={"client_id": self.option("MICROSOFT_CLIENT_ID"), **form},
        )
        return self._tokens(reply)

    # --- Slot 인터페이스 ---

    def authorize_url(
        self, provider: str, *, redirect_uri: str, state: str, scopes: Sequence[str]
    ) -> str:
        self._require(provider)
        query = urllib.parse.urlencode(
            {
                "client_id": self.option("MICROSOFT_CLIENT_ID"),
                "response_type": "code",
                "redirect_uri": redirect_uri,
                "response_mode": "query",
                "scope": " ".join(scopes),
                "state": state,
            }
        )
        return f"{self._base('ms_login')}{_AUTHORIZE_PATH}?{query}"

    def exchange_code(self, provider: str, *, code: str, redirect_uri: str) -> Tokens:
        self._require(provider)
        return self._token_call(
            {"grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri}
        )

    def refresh(self, provider: str, *, refresh_token: str, scopes: Sequence[str]) -> Tokens:
        self._require(provider)
        return self._token_call(
            {
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
                "scope": " ".join(scopes),
            }
        )

    def profile(self, provider: str, tokens: Tokens) -> Profile:
        self._require(provider)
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

    def send_mime(self, provider: str, *, access_token: str, mime: bytes) -> str | None:
        """Graph `sendMail` — MIME 을 Base64 로 싣는다(`Content-Type: text/plain`). 응답은 202."""
        self._require(provider)
        sender, url = self._sender("graph", "POST", _SEND_PATH, bearer=True)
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


class FakeProvider(HttpProvider):
    name: ClassVar[str] = "fake"
    fake: ClassVar[bool] = True
    required_options: ClassVar[frozenset[str]] = frozenset()
    endpoints: ClassVar[Mapping[str, str]] = _FAKE_ENDPOINTS

    def __init__(self, options: Mapping[str, object], *, account: AccountRef) -> None:
        super().__init__({**_FAKE_OPTIONS, **options}, account=account)
