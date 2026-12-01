"""CIMD(OAuth Client ID Metadata Document) — spec/modules/auth.md 「CIMD」.

`client_id` 가 https 주소인 공개 클라이언트(claude.ai MCP 커넥터 등)는 등록 없이
그 주소의 메타데이터 문서로 정해진다. 문서는 SSRF 를 막는 전용 fetcher(`SafeFetcher`)로만 받는다:

- https 만, 사용자 정보(`user@`) 없는 주소만.
- 이름을 한 번 해석해 그 IP 로 연결(DNS 재결속 방지). 해석한 주소 중 하나라도 공개 주소가
  아니면 거부
  (`ipaddress` 판정: 사설·루프백·링크 로컬·CGNAT·IPv6 ULA·미지정·멀티캐스트, 그리고 IPv4 매핑 IPv6).
- 리다이렉트는 따라가지 않고 단계마다 같은 검사를 다시(최대 3단계).
- 연결 3초·전체 5초, 본문 64KB, `Content-Type: application/json` 만.
- 문서의 `client_id` 는 주소와 정확히 같아야 한다. 캐시는 `Cache-Control: max-age`(최대 24시간).
"""

from __future__ import annotations

import http.client
import ipaddress
import json
import re
import socket
import ssl
import threading
import time
import urllib.parse
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, cast

from sandcorp_kit.audit.security import record_security
from sandcorp_kit.auth.conf import auth_section
from sandcorp_kit.auth.models import OAuthClient
from sandcorp_kit.core.clock import now

if TYPE_CHECKING:
    from _typeshed import ReadableBuffer, WriteableBuffer

MAX_REDIRECTS = 3
CONNECT_TIMEOUT = 3.0
TOTAL_TIMEOUT = 5.0
MAX_BYTES = 64 * 1024
MAX_CACHE_SECONDS = 24 * 3600
# CIMD 클라이언트 행 상한 기본값(`AUTH.CIMD_MAX_CLIENTS`).
MAX_CLIENTS = 1000
_REDIRECTS = {301, 302, 303, 307, 308}


class CimdRejected(Exception):
    """메타데이터 문서를 받지 않았다. `reason` 은 보안 기록용 짧은 이름."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True, slots=True)
class RawReply:
    status: int
    headers: Mapping[str, str]  # 이름은 소문자
    body: bytes


@dataclass(frozen=True, slots=True)
class Fetched:
    document: dict[str, object]
    max_age: int


type Resolver = Callable[[str, int], Sequence[str]]
"""(호스트, 포트) → IP 문자열들. 실패는 `OSError`."""


@dataclass(frozen=True, slots=True)
class Connect:
    ip: str
    host: str
    port: int
    target: str
    timeout: float
    deadline: float
    max_bytes: int


type Connector = Callable[[Connect], RawReply]
"""정해진 IP 로 연결해 GET 한 번. 리다이렉트를 따라가지 않는다. 시간 초과는 `TimeoutError`."""


def blocked(address: str) -> bool:
    ip = ipaddress.ip_address(address)
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return True
    return not ip.is_global or ip.is_multicast


def system_resolver(host: str, port: int) -> Sequence[str]:
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return [str(info[4][0]) for info in infos]


class _DeadlineSocket(ssl.SSLSocket):
    """받기·보내기마다 소켓 시간 한도를 남은 시간으로 줄인다.

    1바이트씩 흘려도 전체 마감을 넘지 않는다.
    """

    deadline: float = 0.0

    def _shrink(self) -> None:
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("전체 시간 초과")
        self.settimeout(remaining)

    def recv_into(self, buffer: WriteableBuffer, nbytes: int | None = None, flags: int = 0) -> int:
        self._shrink()
        return super().recv_into(buffer, nbytes, flags)

    def sendall(self, data: ReadableBuffer, flags: int = 0) -> None:
        self._shrink()
        super().sendall(data, flags)


def tls_context() -> ssl.SSLContext:
    """CIMD 받기의 TLS 문맥. 시험은 자체 서명 인증서를 믿는 문맥으로 바꾼다."""
    return ssl.create_default_context()


class _PinnedHTTPS(http.client.HTTPSConnection):
    """이름 대신 정해 둔 IP 로 연결하고, 인증서·SNI 는 원래 호스트 이름으로 본다."""

    def __init__(self, call: Connect) -> None:
        super().__init__(call.host, call.port, timeout=call.timeout)
        self._call = call

    def connect(self) -> None:
        call = self._call
        sock = socket.create_connection((call.ip, call.port), call.timeout)
        sock.settimeout(max(call.deadline - time.monotonic(), 0.001))  # TLS 악수까지 마감 안에
        context = tls_context()
        context.sslsocket_class = _DeadlineSocket
        wrapped = context.wrap_socket(sock, server_hostname=call.host)
        assert isinstance(wrapped, _DeadlineSocket)
        wrapped.deadline = call.deadline
        self.sock = wrapped


def https_connector(call: Connect) -> RawReply:
    """연결·헤더·본문 전체가 `call.deadline` 안에 끝난다(넘으면 `TimeoutError`)."""
    connection = _PinnedHTTPS(call)
    try:
        connection.request("GET", call.target, headers={"Accept": "application/json"})
        response = connection.getresponse()
        body = b""
        while len(body) <= call.max_bytes:
            chunk = response.read1(8192)
            if not chunk:
                break
            body += chunk
        headers = {name.lower(): value for name, value in response.getheaders()}
        return RawReply(response.status, headers, body)
    except ssl.SSLError as error:
        if time.monotonic() >= call.deadline:
            raise TimeoutError("전체 시간 초과") from error
        raise
    finally:
        connection.close()


@dataclass(slots=True)
class SafeFetcher:
    resolver: Resolver = system_resolver
    connector: Connector = https_connector
    monotonic: Callable[[], float] = field(default=time.monotonic)

    def __call__(self, url: str) -> Fetched:
        deadline = self.monotonic() + TOTAL_TIMEOUT
        current = url
        for _ in range(MAX_REDIRECTS + 1):
            reply = self._get(current, deadline)
            if reply.status in _REDIRECTS:
                location = reply.headers.get("location")
                if not location:
                    raise CimdRejected("status")
                current = urllib.parse.urljoin(current, location)
                continue
            return _document(reply)
        raise CimdRejected("redirects")

    def _resolve(self, host: str, port: int, deadline: float) -> list[str]:
        """이름 해석도 전체 마감 안에서 — `getaddrinfo` 는 끊을 수 없어 데몬 스레드로 돌리고
        남은 시간만 기다린다(늦게 끝난 스레드는 결과를 버린다)."""
        remaining = deadline - self.monotonic()
        if remaining <= 0:
            raise CimdRejected("timeout")
        outcome: list[list[str] | Exception] = []

        def run() -> None:
            try:
                outcome.append(list(self.resolver(host, port)))
            except Exception as error:  # 호출한 스레드에서 다시 던진다
                outcome.append(error)

        worker = threading.Thread(target=run, name="kit-cimd-dns", daemon=True)
        worker.start()
        worker.join(remaining)
        if not outcome:
            raise CimdRejected("timeout")
        result = outcome[0]
        if isinstance(result, OSError):
            raise CimdRejected("dns") from result
        if isinstance(result, Exception):
            raise result
        return result

    def _get(self, url: str, deadline: float) -> RawReply:
        parts = urllib.parse.urlsplit(url)
        if parts.scheme != "https" or not parts.hostname or parts.username or parts.password:
            raise CimdRejected("url")
        try:
            port = parts.port or 443
        except ValueError as error:
            raise CimdRejected("url") from error
        addresses = self._resolve(parts.hostname, port, deadline)
        try:
            if not addresses or any(blocked(address) for address in addresses):
                raise CimdRejected("address")
        except ValueError as error:
            raise CimdRejected("address") from error
        remaining = deadline - self.monotonic()
        if remaining <= 0:
            raise CimdRejected("timeout")
        target = parts.path or "/"
        if parts.query:
            target += "?" + parts.query
        call = Connect(
            ip=addresses[0],
            host=parts.hostname,
            port=port,
            target=target,
            timeout=min(CONNECT_TIMEOUT, remaining),
            deadline=deadline,
            max_bytes=MAX_BYTES,
        )
        try:
            reply = self.connector(call)
        except TimeoutError as error:
            raise CimdRejected("timeout") from error
        except (OSError, http.client.HTTPException) as error:
            raise CimdRejected("connect") from error
        if self.monotonic() > deadline:
            raise CimdRejected("timeout")
        return reply


_MAX_AGE = re.compile(r"max-age\s*=\s*(\d+)")


def _document(reply: RawReply) -> Fetched:
    if reply.status != 200:
        raise CimdRejected("status")
    content_type = reply.headers.get("content-type", "").split(";")[0].strip().lower()
    if content_type != "application/json":
        raise CimdRejected("content_type")
    if len(reply.body) > MAX_BYTES:
        raise CimdRejected("too_large")
    try:
        document: object = json.loads(reply.body)
    except ValueError as error:
        raise CimdRejected("json") from error
    if not isinstance(document, dict):
        raise CimdRejected("json")
    cache = reply.headers.get("cache-control", "").lower()
    found = _MAX_AGE.search(cache)
    max_age = 0 if "no-store" in cache or found is None else int(found.group(1))
    return Fetched(cast(dict[str, object], document), min(max_age, MAX_CACHE_SECONDS))


type Fetcher = Callable[[str], Fetched]
_overrides: list[Fetcher] = []


def fetcher() -> Fetcher:
    return _overrides[-1] if _overrides else SafeFetcher()


@contextmanager
def use_fetcher(value: Fetcher) -> Iterator[Fetcher]:
    """시험이 가짜 해석기·연결기를 꽂은 fetcher 로 바꾼다(실네트워크 없음)."""
    _overrides.append(value)
    try:
        yield value
    finally:
        _overrides.remove(value)


def enabled() -> bool:
    return bool(auth_section().get("CIMD", False))


def is_metadata_url(client_id: str) -> bool:
    return client_id.startswith("https://")


def _strings(value: object) -> list[str] | None:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        return None
    return cast(list[str], value)


@dataclass(frozen=True, slots=True)
class Metadata:
    name: str
    redirect_uris: list[str]
    max_age: int


def fetch_metadata(url: str) -> Metadata:
    """주소의 문서를 받아 검사한다. 거부는 `CimdRejected(reason)`."""
    fetched = fetcher()(url)
    document = fetched.document
    if document.get("client_id") != url:
        raise CimdRejected("client_id")
    redirect_uris = _strings(document.get("redirect_uris"))
    if not redirect_uris or any(
        urllib.parse.urlsplit(uri).scheme != "https" for uri in redirect_uris
    ):
        raise CimdRejected("redirect_uris")
    if document.get("token_endpoint_auth_method", "none") != "none":
        raise CimdRejected("auth_method")
    name = document.get("client_name")
    return Metadata((name if isinstance(name, str) else url)[:255], redirect_uris, fetched.max_age)


def _room_for_new_client(at: datetime) -> bool:
    """CIMD 행이 상한에 닿았으면 지운 뒤 다시 센다.

    지우는 행: 문서 캐시가 지났고 아무도 쓰지 않은 행(동의·리프레시 패밀리·인가 코드 없음).
    """
    limit = int(cast(int, auth_section().get("CIMD_MAX_CLIENTS", MAX_CLIENTS)))
    cimd_rows = OAuthClient.objects.exclude(metadata_url="")
    if cimd_rows.count() < limit:
        return True
    from sandcorp_kit.auth.models import AuthorizationCode, Consent, RefreshTokenFamily

    cimd_rows.filter(metadata_expires_at__lte=at).exclude(
        pk__in=Consent.objects.values("client_id")
    ).exclude(pk__in=RefreshTokenFamily.objects.values("client_id")).exclude(
        pk__in=AuthorizationCode.objects.values("client_id")
    ).delete()
    return cimd_rows.count() < limit


def client_from_metadata(url: str) -> OAuthClient | None:
    """주소의 메타데이터 문서로 정한 공개 클라이언트. CIMD 가 꺼졌거나 문서를 못 받으면 None."""
    if not enabled() or len(url) > 512:
        return None
    row = OAuthClient.objects.filter(client_id=url).first()
    if row is not None and not row.active:
        return None
    at = now()
    if row is not None and row.metadata_expires_at is not None and row.metadata_expires_at > at:
        return row
    try:
        metadata = fetch_metadata(url)
    except CimdRejected as error:
        record_security("auth.cimd.rejected", error.reason, meta={"client_id": url})
        return None
    fields = {
        "name": metadata.name,
        "type": OAuthClient.Type.PUBLIC,
        "secret_hash": "",
        "redirect_uris": metadata.redirect_uris,
        "metadata_url": url,
        "metadata_expires_at": at + timedelta(seconds=metadata.max_age),
        "allowed_scopes": list(cast(Sequence[str], auth_section().get("CIMD_SCOPES", []))),
    }
    if row is None:
        if not _room_for_new_client(at):
            record_security("auth.cimd.rejected", "capacity", meta={"client_id": url})
            return None
        return OAuthClient.objects.create(client_id=url, created_at=at, **fields)
    for name_, value in fields.items():
        setattr(row, name_, value)
    row.save()
    return row
