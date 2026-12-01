"""전송기 — `public`(바깥 입력 주소)·`configured`(배포 설정 출처).

spec/modules/core.md 「안전한 외부 HTTP」.

호출 단위 효과: 첫 홉에서 거부되면 `OutboundRefused`(바이트 0). 앞 홉이 요청 바이트를 이미 썼는데
뒤 홉이 거부·실패하면 `OutboundFailed(stage=redirect, effect=possible)`.
"""

from __future__ import annotations

import json as jsonlib
import urllib.parse
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass

from sandcorp_kit.core.effects import guard_effect
from sandcorp_kit.core.errors import KitConfigError
from sandcorp_kit.core.outbound.address import Ip, Url, allow_list, check, parse
from sandcorp_kit.core.outbound.errors import OutboundFailed, OutboundRefused
from sandcorp_kit.core.outbound.wire import Limits, Network, RawReply, Request, masked

REDIRECTS = frozenset({301, 302, 303, 307, 308})
_ALWAYS_SECRET = frozenset({"authorization", "cookie", "proxy-authorization"})

type JSON = bool | int | float | str | list[JSON] | dict[str, JSON] | None


@dataclass(frozen=True, slots=True)
class Target:
    """비밀이 실릴 정확한 요청 — 출처(`scheme://host:port`)·메서드·경로(접두어 아님, 쿼리 제외)."""

    origin: str
    method: str
    path: str

    def __post_init__(self) -> None:
        url = parse(self.origin)
        object.__setattr__(self, "origin", url.origin)
        object.__setattr__(self, "method", self.method.upper())
        object.__setattr__(self, "path", self.path or "/")


def _targets(to: Target | Iterable[Target]) -> frozenset[Target]:
    found = frozenset([to]) if isinstance(to, Target) else frozenset(to)
    if not found:
        raise KitConfigError("비밀에는 대상 Target 이 하나 이상 있어야 한다")
    return found


class _Secret:
    __slots__ = ("to",)

    def __init__(self, to: Target | Iterable[Target]) -> None:
        self.to = _targets(to)

    def __repr__(self) -> str:  # 값은 드러내지 않는다
        return f"{type(self).__name__}(to={sorted(map(repr, self.to))})"


class Header(_Secret):
    """비밀 머리(`x-api-key` 등) — 대상 요청에만."""

    __slots__ = ("name", "value")

    def __init__(self, name: str, value: str, *, to: Target | Iterable[Target]) -> None:
        super().__init__(to)
        self.name = name
        self.value = value


class FormField(_Secret):
    """폼 본문 비밀 칸(`client_secret` 등) — 대상 요청의 `form=` 에만."""

    __slots__ = ("name", "value")

    def __init__(self, name: str, value: str, *, to: Target | Iterable[Target]) -> None:
        super().__init__(to)
        self.name = name
        self.value = value


type SignFn = Callable[[str, str, bytes], Mapping[str, str]]
"""(메서드, 경로, 본문) → 더할 머리. 보낼 때마다 한 번 불린다."""


class Signer(_Secret):
    """요청마다 다른 서명 머리(솔라피 HMAC 등)."""

    __slots__ = ("fn",)

    def __init__(self, fn: SignFn, *, to: Target | Iterable[Target]) -> None:
        super().__init__(to)
        self.fn = fn


type Credential = Header | FormField | Signer


@dataclass(frozen=True, slots=True)
class Reply:
    status: int
    headers: Mapping[str, str]  # 이름은 소문자
    body: bytes
    url: str  # 마지막 홉

    def json(self) -> JSON:
        """본문 JSON. 형식 오류는 `OutboundFailed(decode, possible)`(효과는 났을 수 있다)."""
        try:
            value: JSON = jsonlib.loads(self.body)
        except ValueError as error:
            raise OutboundFailed("decode", "possible", "json") from error
        return value


@dataclass(frozen=True, slots=True, repr=False)
class _Prepared:
    url: Url
    trusted: bool
    headers: tuple[tuple[str, str], ...]
    body: bytes
    signers: tuple[Signer, ...]

    def __repr__(self) -> str:
        return (
            f"_Prepared({self.url!r}, trusted={self.trusted}, "
            f"{masked(self.headers, self.body)}, signers={self.signers!r})"
        )


_MISSING = object()


class Transmitter:
    """바깥 HTTP 의 유일한 길. `public()`·`configured()` 로 만든다."""

    def __init__(
        self,
        *,
        name: str,
        origins: frozenset[str] | None,
        limits: Limits,
        credentials: tuple[Credential, ...] = (),
        bearer_to: frozenset[Target] = frozenset(),
        network: Network | None = None,
    ) -> None:
        self.name = name
        self.origins = origins  # None 이면 public
        self.limits = limits
        self.credentials = credentials
        self.bearer_to = bearer_to
        self.network = network or Network()

    def __repr__(self) -> str:
        kind = "public" if self.origins is None else f"configured({self.name!r})"
        return f"<Transmitter {kind}>"

    @property
    def is_public(self) -> bool:
        return self.origins is None

    def fetch(
        self,
        url: str,
        *,
        method: str = "GET",
        headers: Mapping[str, str] | None = None,
        json: object = _MISSING,
        form: Mapping[str, str] | None = None,
        body: bytes | None = None,
        bearer: str | None = None,
    ) -> Reply:
        """요청 하나. 거부는 `OutboundRefused`(바이트 0), 실패는 `OutboundFailed(stage, effect)`.

        HTTP 상태는 무엇이든 `Reply` 로 돌려준다. `public` 은 GET·HEAD 의 3xx 만 `limits.redirects`
        만큼 따른다(그 뒤의 3xx 는 그대로), `configured` 는 따르지 않는다.
        """
        guard_effect("전송기 fetch")
        method = method.upper()
        deadline = self.network.monotonic() + self.limits.total
        allow = allow_list()
        current, hop, wrote = url, 0, False
        while True:
            try:
                prepared = self._prepare(current, method, headers, json, form, body, bearer, allow)
                ip = self._address(prepared, deadline)
                raw = self._send(prepared, method, ip, deadline)
            except OutboundRefused as refused:
                if not wrote:
                    raise
                raise OutboundFailed("redirect", "possible", refused.reason) from refused
            except OutboundFailed as failed:
                if wrote and failed.effect == "none":
                    raise OutboundFailed("redirect", "possible", failed.reason) from failed
                raise
            wrote = True
            if self.network.monotonic() > deadline:
                raise OutboundFailed("body", "possible", "timeout")
            encoding = raw.headers.get("content-encoding", "identity").strip().lower()
            if encoding not in ("", "identity"):
                raise OutboundFailed("decode", "possible", "encoding")
            location = raw.headers.get("location")
            if (
                self.is_public
                and method in ("GET", "HEAD")
                and raw.status in REDIRECTS
                and location
                and hop < self.limits.redirects
            ):
                current = urllib.parse.urljoin(current, location)
                hop += 1
                continue
            return Reply(raw.status, raw.headers, raw.body, current)

    def _prepare(
        self,
        url: str,
        method: str,
        headers: Mapping[str, str] | None,
        json: object,
        form: Mapping[str, str] | None,
        body: bytes | None,
        bearer: str | None,
        allow: frozenset[str],
    ) -> _Prepared:
        parsed = parse(url)
        origin = parsed.origin
        trusted = self.origins is not None and origin in allow  # 허용 목록은 configured 에만
        given = dict(headers or {})
        forbidden = _ALWAYS_SECRET | {
            c.name.lower() for c in self.credentials if isinstance(c, Header)
        }
        if any(name.lower() in forbidden for name in given):
            raise OutboundRefused("credentials")
        form_secrets = {c.name for c in self.credentials if isinstance(c, FormField)}
        if form is not None and form_secrets & form.keys():
            raise OutboundRefused("credentials")
        if isinstance(json, dict) and form_secrets & json.keys():
            raise OutboundRefused("credentials")
        if self.origins is None:
            if bearer is not None:
                raise OutboundRefused("credentials")
            if not trusted and parsed.scheme != "https":
                raise OutboundRefused("scheme")
            if not trusted and parsed.port != 443:
                raise OutboundRefused("port")
        else:
            if origin not in self.origins:
                # 교차 출처 판정을 먼저 — 비밀이 필요한 요청을 비밀 없이 보내지 않는다.
                raise OutboundRefused("credentials" if bearer is not None else "origin")
            if bearer is not None and Target(origin, method, parsed.path) not in self.bearer_to:
                raise OutboundRefused("credentials")
            if not trusted and parsed.scheme != "https":
                raise OutboundRefused("scheme")
        target = Target(origin, method, parsed.path)
        mine = [c for c in self.credentials if target in c.to]
        out: list[tuple[str, str]] = [("Accept-Encoding", "identity")]
        out += list(given.items())
        out += [(c.name, c.value) for c in mine if isinstance(c, Header)]
        if bearer is not None:
            out.append(("Authorization", f"Bearer {bearer}"))
        payload = b""
        if form is not None:
            fields = dict(form) | {c.name: c.value for c in mine if isinstance(c, FormField)}
            payload = urllib.parse.urlencode(fields).encode()
            out.append(("Content-Type", "application/x-www-form-urlencoded"))
        elif json is not _MISSING:
            payload = jsonlib.dumps(json).encode()
            out.append(("Content-Type", "application/json"))
        elif body is not None:
            payload = body
        signers = tuple(c for c in mine if isinstance(c, Signer))
        return _Prepared(parsed, trusted, tuple(out), payload, signers)

    def _address(self, prepared: _Prepared, deadline: float) -> Ip:
        url = prepared.url
        if url.literal is not None:
            answer = [str(url.literal)]
        else:
            answer = self.network.resolve(url.host, url.port, deadline)
        return check(answer, trusted=prepared.trusted)[0]  # 재결속 막기 — 해석은 한 번, 첫 IP

    def _send(self, prepared: _Prepared, method: str, ip: Ip, deadline: float) -> RawReply:
        remaining = deadline - self.network.monotonic()
        if remaining <= 0:
            raise OutboundFailed("connect", "none", "timeout")
        url = prepared.url
        headers = list(prepared.headers)
        for signer in prepared.signers:
            headers += list(signer.fn(method, url.path, prepared.body).items())
        if prepared.body or method in ("POST", "PUT", "PATCH"):
            headers.append(("Content-Length", str(len(prepared.body))))
        request = Request(
            ip=str(ip),
            scheme=url.scheme,
            host=url.host,
            port=url.port,
            method=method,
            target=url.target,
            headers=tuple(headers),
            body=prepared.body,
            connect_timeout=min(self.limits.connect, remaining),
            deadline=deadline,
            max_bytes=self.limits.max_bytes,
        )
        return self.network.connector(request)


def public(limits: Limits = Limits.METADATA, *, network: Network | None = None) -> Transmitter:
    """바깥 입력 주소용 — https·443·공인 주소만, 자격증명 없음. `OUTBOUND.ALLOW` 를 보지 않는다
    (302 로 따라간 홉 포함 — 허용 목록은 배포 설정 출처 `configured` 에만)."""
    return Transmitter(name="public", origins=None, limits=limits, network=network)


def configured(
    name: str,
    *,
    origins: Iterable[str],
    limits: Limits,
    credentials: Iterable[Credential] = (),
    bearer_to: Iterable[Target] = (),
    network: Network | None = None,
) -> Transmitter:
    """배포 설정에서 발급하는 전송기. 비밀마다 대상 `Target` 의 출처는 `origins` 안이어야 한다."""
    exact = frozenset(parse(origin).origin for origin in origins)
    if not exact:
        raise KitConfigError(f"전송기 {name}: origins 가 비었다")
    secrets = tuple(credentials)
    bearer = frozenset(bearer_to)
    for target in [t for c in secrets for t in c.to] + list(bearer):
        if target.origin not in exact:
            raise KitConfigError(f"전송기 {name}: 비밀 대상 {target.origin} 이 origins 밖이다")
    return Transmitter(
        name=name,
        origins=exact,
        limits=limits,
        credentials=secrets,
        bearer_to=bearer,
        network=network,
    )
