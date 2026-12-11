"""Anthropic workload identity federation(spec/modules/ai.md 「FEDERATION」).

API 키 대신 외부 OIDC 발급자의 짧은 JWT 를 Anthropic 액세스 토큰으로 바꿔(`POST /v1/oauth/token`)
`authorization: Bearer` 로 부른다. 이 모듈은 계정 옵션 `FEDERATION` 의 검증·신원 토큰 공급자·교환·
프로세스 캐시를 맡고, 호출(401 재시도 포함)은 `providers.AnthropicProvider` 가 한다.

- 교환·신원 요청도 관문(`core.outbound` `configured`) — 출처는 각각 Anthropic token URL·발급자 token
  endpoint 의 출처 하나이고 `OUTBOUND.ALLOW` 를 따른다. 액세스 토큰은 `Signer` 로 끝점에만 싣는다.
- 캐시는 계정(별칭)별 프로세스 사전 + 스레드 잠금. 시각은 코어 clock — 시험이 당긴다.
- 비밀(client_secret)·JWT·액세스 토큰은 예외 메시지·repr 에 싣지 않는다.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import ClassVar, Protocol, cast

from django.utils.module_loading import import_string

from sandcorp_kit.ai.llm import ProviderError
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.errors import KitConfigError
from sandcorp_kit.core.ext import AccountRef
from sandcorp_kit.core.outbound import (
    FormField,
    Limits,
    Network,
    OutboundFailed,
    OutboundRefused,
    Signer,
    Target,
    configured,
    parse,
)

__all__ = [
    "IDENTITY_KINDS",
    "FederationConfig",
    "FederationSession",
    "FileIdentity",
    "IdentityProvider",
    "OidcClientCredentials",
    "parse_config",
    "problems",
    "reset",
]

GRANT_TYPE = "urn:ietf:params:oauth:grant-type:jwt-bearer"
TOKEN_PATH = "/v1/oauth/token"
REFRESH_MARGIN = 120.0  # 만료 이만큼 앞에서 다시 교환
SHORT_LIFETIME = 240.0  # 수명이 이보다 짧으면 절반 지점에서 다시 교환
DEFAULT_LIFETIME = 60.0  # 응답에 `expires_in` 이 없을 때(Anthropic 의 최소 수명)

# 신원 토큰 공급자 이름 표 — 값은 클래스의 점 경로. `IDENTITY.KIND` 는 이 이름이나 점 경로.
IDENTITY_KINDS: dict[str, str] = {
    "oidc_client_credentials": "sandcorp_kit.ai.federation.OidcClientCredentials",
    "file": "sandcorp_kit.ai.federation.FileIdentity",
}


def _text(options: Mapping[str, object], key: str) -> str:
    value = options.get(key)
    return value.strip() if isinstance(value, str) else ""


class IdentityProvider(Protocol):
    """교환할 때마다 새 JWT 를 낸다(Anthropic 은 `jti` 를 발급자당 한 번만 받는다)."""

    required: ClassVar[tuple[str, ...]]

    @classmethod
    def build(cls, options: Mapping[str, object], *, network: Network | None) -> IdentityProvider:
        """검증된 `IDENTITY` 옵션으로 만든다."""

    @classmethod
    def problems(cls, options: Mapping[str, object]) -> list[str]:
        """옵션의 틀린 곳(없으면 빈 목록). 값은 싣지 않는다."""

    def fetch(self, *, limits: Limits) -> str:
        """JWT 하나. 실패는 `ProviderError(answered=False)`(비밀·JWT 없는 메시지)."""


def _required_problems(required: tuple[str, ...], options: Mapping[str, object]) -> list[str]:
    return [f"IDENTITY.{key} 가 없다" for key in required if not _text(options, key)]


class OidcClientCredentials:
    """OAuth2 client_credentials 로 발급자 token endpoint 에서 JWT 액세스 토큰을 받는다.

    `client_secret` 은 그 endpoint 의 POST 폼에만 실린다(`FormField`)."""

    required: ClassVar[tuple[str, ...]] = ("TOKEN_URL", "CLIENT_ID", "CLIENT_SECRET")

    def __init__(self, options: Mapping[str, object], *, network: Network | None = None) -> None:
        self._url = _text(options, "TOKEN_URL")
        self._client_id = _text(options, "CLIENT_ID")
        self._secret = _text(options, "CLIENT_SECRET")
        self._resource = _text(options, "RESOURCE")
        self._scope = _text(options, "SCOPE")
        self._network = network

    def __repr__(self) -> str:
        return f"OidcClientCredentials(client_id={self._client_id!r})"

    @classmethod
    def build(
        cls, options: Mapping[str, object], *, network: Network | None
    ) -> OidcClientCredentials:
        return cls(options, network=network)

    @classmethod
    def problems(cls, options: Mapping[str, object]) -> list[str]:
        found = _required_problems(cls.required, options)
        url = _text(options, "TOKEN_URL")
        if url:
            try:
                parse(url)
            except OutboundRefused:
                found.append("IDENTITY.TOKEN_URL 이 주소가 아니다")
        return found

    def fetch(self, *, limits: Limits) -> str:
        url = parse(self._url)
        target = Target(url.origin, "POST", url.path)
        sender = configured(
            "ai.provider/anthropic/identity",
            origins=[url.origin],
            limits=limits,
            credentials=[FormField("client_secret", self._secret, to=target)],
            network=self._network,
        )
        form = {"grant_type": "client_credentials", "client_id": self._client_id}
        if self._resource:
            form["resource"] = self._resource
        if self._scope:
            form["scope"] = self._scope
        try:
            reply = sender.fetch(self._url, method="POST", form=form)
        except OutboundRefused as error:
            raise ProviderError(f"신원 발급자 관문 거부: {error.reason}", answered=False) from error
        except OutboundFailed as error:
            raise ProviderError(
                f"신원 발급자 연결 실패: {error.stage}/{error.reason}", answered=False
            ) from error
        if reply.status != 200:
            raise ProviderError(f"신원 발급자 거부(HTTP {reply.status})", answered=False)
        try:
            data = json.loads(reply.body or b"{}")
        except ValueError as error:
            raise ProviderError("신원 발급자 응답이 JSON 이 아니다", answered=False) from error
        token = data.get("access_token") if isinstance(data, dict) else None
        return _jwt(token)


class FileIdentity:
    """`PATH` 의 JWT 를 교환할 때마다 읽는다(시험·쿠버네티스 투영 토큰 같은 다른 환경용)."""

    required: ClassVar[tuple[str, ...]] = ("PATH",)

    def __init__(self, options: Mapping[str, object]) -> None:
        self._path = Path(_text(options, "PATH"))

    def __repr__(self) -> str:
        return "FileIdentity()"

    @classmethod
    def build(cls, options: Mapping[str, object], *, network: Network | None) -> FileIdentity:
        return cls(options)

    @classmethod
    def problems(cls, options: Mapping[str, object]) -> list[str]:
        return _required_problems(cls.required, options)

    def fetch(self, *, limits: Limits) -> str:
        try:
            token = self._path.read_text().strip()
        except (OSError, UnicodeDecodeError) as error:
            raise ProviderError(
                f"신원 토큰 파일을 읽지 못했다({type(error).__name__})", answered=False
            ) from error
        return _jwt(token)


def _jwt(token: object) -> str:
    if not isinstance(token, str) or token.count(".") != 2 or not all(token.split(".")):
        raise ProviderError("신원 토큰이 JWT 모양이 아니다", answered=False)
    return token


def _identity_class(kind: str) -> type[IdentityProvider] | None:
    """이름 표나 점 경로 → 클래스. 모르면 `None`."""
    path = IDENTITY_KINDS.get(kind) or (kind if "." in kind else "")
    if not path:
        return None
    try:
        found = import_string(path)
    except ImportError:
        return None
    return cast("type[IdentityProvider]", found) if isinstance(found, type) else None


@dataclass(frozen=True, slots=True)
class FederationConfig:
    rule_id: str
    organization_id: str
    service_account_id: str
    workspace_id: str
    token_url: str  # 빈 글이면 `<BASE_URL>/v1/oauth/token`
    kind: str
    identity: Mapping[str, object]

    def fingerprint(self) -> tuple[str, ...]:
        """캐시 열쇠 — 비밀이 아닌 칸만(규칙·조직·서비스 계정·작업 공간·token URL)."""
        return (
            self.rule_id,
            self.organization_id,
            self.service_account_id,
            self.workspace_id,
            self.token_url,
        )


def problems(options: Mapping[str, object]) -> list[str]:
    """계정 `OPTIONS` 의 자격 설정이 틀린 곳(시작 검사 `kit_ai.E004`). 비밀 값은 싣지 않는다."""
    federation = options.get("FEDERATION")
    if federation is None:
        return []
    found: list[str] = []
    if options.get("API_KEY"):
        found.append("API_KEY 와 FEDERATION 을 함께 줄 수 없다 — 하나만 쓴다")
    if not isinstance(federation, Mapping):
        return [*found, "FEDERATION 은 사전이다"]
    body = cast(Mapping[str, object], federation)
    for key in ("RULE_ID", "ORGANIZATION_ID"):
        if not _text(body, key):
            found.append(f"FEDERATION.{key} 가 없다")
    token_url = _text(body, "TOKEN_URL")
    if token_url:
        try:
            parse(token_url)
        except OutboundRefused:
            found.append("FEDERATION.TOKEN_URL 이 주소가 아니다")
    identity = body.get("IDENTITY")
    if not isinstance(identity, Mapping):
        return [*found, "FEDERATION.IDENTITY 가 없다(사전)"]
    ident = cast(Mapping[str, object], identity)
    kind = _text(ident, "KIND")
    if not kind:
        return [*found, "FEDERATION.IDENTITY.KIND 가 없다"]
    cls = _identity_class(kind)
    if cls is None:
        known = ", ".join(sorted(IDENTITY_KINDS))
        return [*found, f"FEDERATION.IDENTITY.KIND {kind!r} 를 모른다(이름: {known}, 또는 점 경로)"]
    return [*found, *cls.problems(ident)]


def parse_config(options: Mapping[str, object]) -> FederationConfig | None:
    """`FEDERATION` 이 없으면 `None`. 틀렸으면 `KitConfigError`(시작 검사가 먼저 잡는다)."""
    if options.get("FEDERATION") is None:
        return None
    if found := problems(options):
        raise KitConfigError("Anthropic 자격 설정: " + "; ".join(found))
    body = cast(Mapping[str, object], options["FEDERATION"])
    identity = cast(Mapping[str, object], body["IDENTITY"])
    return FederationConfig(
        _text(body, "RULE_ID"),
        _text(body, "ORGANIZATION_ID"),
        _text(body, "SERVICE_ACCOUNT_ID"),
        _text(body, "WORKSPACE_ID"),
        _text(body, "TOKEN_URL"),
        _text(identity, "KIND"),
        dict(identity),
    )


# ── 프로세스 캐시 ───────────────────────────────────────────────────


@dataclass(slots=True)
class _Entry:
    token: str
    refresh_at: datetime

    def __repr__(self) -> str:  # 토큰은 드러내지 않는다
        return f"_Entry(refresh_at={self.refresh_at.isoformat()})"


_cache: dict[tuple[str, ...], _Entry] = {}
_locks: dict[tuple[str, ...], threading.Lock] = {}
_guard = threading.Lock()


def reset() -> None:
    """캐시를 비운다(시험·설정 바꾼 뒤)."""
    with _guard:
        _cache.clear()
        _locks.clear()


class FederationSession:
    """한 계정의 교환·캐시. `token()` 이 유효한 액세스 토큰을, `invalidate()` 가 다음 `token()` 을
    다시 교환하게 한다. 같은 (계정, 설정) 의 세션들은 캐시를 나눈다."""

    def __init__(
        self,
        config: FederationConfig,
        *,
        base_url: str,
        account: AccountRef,
        network: Network | None = None,
    ) -> None:
        self.config = config
        self.network = network
        self._url = config.token_url or base_url.rstrip("/") + TOKEN_PATH
        self._key = (account.adapter, account.alias, account.id, *config.fingerprint())

    def __repr__(self) -> str:
        return f"FederationSession(rule={self.config.rule_id!r})"

    def token(self, *, limits: Limits = Limits.API) -> str:
        """캐시에 유효한 토큰이 있으면 그것, 없으면(또는 곧 만료면) 한 번 교환한다."""
        with _guard:
            entry = _cache.get(self._key)
            if entry is not None and now() < entry.refresh_at:
                return entry.token
            lock = _locks.setdefault(self._key, threading.Lock())
        with lock:  # 같은 계정의 동시 호출은 교환 하나를 기다린다
            with _guard:
                entry = _cache.get(self._key)
            if entry is not None and now() < entry.refresh_at:
                return entry.token
            entry = self._exchange(limits)
            with _guard:
                _cache[self._key] = entry
            return entry.token

    def invalidate(self) -> None:
        with _guard:
            _cache.pop(self._key, None)

    def signer(self, target: Target) -> Signer:
        """보낼 때마다 캐시에서 꺼낸 토큰으로 `authorization` 을 만든다 — `target` 요청에만."""
        return Signer(
            lambda method, path, body: {"authorization": f"Bearer {self.token()}"}, to=target
        )

    # --- 교환 ---

    def _identity(self) -> IdentityProvider:
        cls = _identity_class(self.config.kind)
        if cls is None:  # 시작 검사가 먼저 잡는다
            raise ProviderError("신원 공급자를 모른다", answered=False)
        return cls.build(self.config.identity, network=self.network)

    def _exchange(self, limits: Limits) -> _Entry:
        assertion = self._identity().fetch(limits=limits)  # 교환마다 새 JWT(jti 한 번)
        url = parse(self._url)
        sender = configured(
            "ai.provider/anthropic/federation",
            origins=[url.origin],
            limits=limits,
            network=self.network,
        )
        payload: dict[str, str] = {
            "grant_type": GRANT_TYPE,
            "assertion": assertion,
            "federation_rule_id": self.config.rule_id,
            "organization_id": self.config.organization_id,
        }
        if self.config.service_account_id:
            payload["service_account_id"] = self.config.service_account_id
        if self.config.workspace_id:
            payload["workspace_id"] = self.config.workspace_id
        try:
            reply = sender.fetch(self._url, method="POST", json=payload)
        except OutboundRefused as error:
            raise ProviderError(f"토큰 교환 관문 거부: {error.reason}", answered=False) from error
        except OutboundFailed as error:
            raise ProviderError(
                f"토큰 교환 연결 실패: {error.stage}/{error.reason}", answered=False
            ) from error
        try:
            data = json.loads(reply.body or b"{}")
        except ValueError:
            data = None
        if reply.status != 200:
            raise ProviderError(_rejected(reply.status, data), answered=False)
        if not isinstance(data, dict):
            raise ProviderError("토큰 교환 응답이 JSON 이 아니다", answered=False)
        token = data.get("access_token")
        if not isinstance(token, str) or not token:
            raise ProviderError("토큰 교환 응답에 access_token 이 없다", answered=False)
        kind = data.get("token_type")
        if isinstance(kind, str) and kind.lower() != "bearer":
            raise ProviderError("토큰 교환 응답의 token_type 이 Bearer 가 아니다", answered=False)
        return _Entry(token, now() + timedelta(seconds=_refresh_after(data.get("expires_in"))))


def _refresh_after(expires_in: object) -> float:
    """수명(초)에서 다시 교환할 때까지 초 — 만료 120초 앞, 수명이 240초 미만이면 절반."""
    ok = isinstance(expires_in, int | float) and not isinstance(expires_in, bool) and expires_in > 0
    lifetime = float(cast(float, expires_in)) if ok else DEFAULT_LIFETIME
    return lifetime / 2 if lifetime < SHORT_LIFETIME else lifetime - REFRESH_MARGIN


def _rejected(status: int, data: object) -> str:
    """거부 메시지 — 상태와 오류 종류(`type`)만. 본문의 글은 싣지 않는다."""
    error = data.get("error") if isinstance(data, dict) else None
    kind = error.get("type") if isinstance(error, dict) else None
    shown = kind if isinstance(kind, str) and kind.isidentifier() and len(kind) <= 64 else ""
    return f"토큰 교환 거부(HTTP {status}{f' {shown}' if shown else ''})"
