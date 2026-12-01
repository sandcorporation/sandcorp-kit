"""주소 판정(순수) — URL 정규화·허용 계열·허용 목록.

벡터 `spec/vectors/core/outbound-addresses.json`.
"""

from __future__ import annotations

import ipaddress
import re
import urllib.parse
from collections.abc import Sequence
from dataclasses import dataclass
from typing import cast

from sandcorp_kit.core.conf import kit_settings
from sandcorp_kit.core.outbound.errors import OutboundFailed, OutboundRefused

type Ip = ipaddress.IPv4Address | ipaddress.IPv6Address

_OCTET = r"(25[0-5]|2[0-4]\d|1\d\d|[1-9]\d|\d)"
_DOTTED = re.compile(rf"{_OCTET}(\.{_OCTET}){{3}}")
# 마지막 라벨이 숫자(10진·8진·16진)면 비표준 IPv4 리터럴이다(`127.1`·`0x7f.1`·`2130706433`).
_NUMERIC_LABEL = re.compile(r"(0x[0-9a-f]*|\d+)", re.IGNORECASE)
_LABEL = re.compile(r"[a-z0-9_]([a-z0-9_-]{0,61}[a-z0-9_])?")
_DEFAULT_PORT = {"https": 443, "http": 80}

# 전환 대역 — 풀어 다시 판정하지 않고 거부한다(런타임마다 다른 풀이를 믿지 않는다).
_TRANSITION = tuple(
    ipaddress.IPv6Network(net)
    for net in ("64:ff9b::/96", "64:ff9b:1::/48", "2002::/16", "2001::/32", "::/96")
)
_GLOBAL_UNICAST = ipaddress.IPv6Network("2000::/3")


@dataclass(frozen=True, slots=True)
class Url:
    scheme: str
    host: str  # IDNA·소문자 이름 또는 IP 문자열(괄호 없음)
    port: int
    path: str
    query: str
    literal: Ip | None

    @property
    def origin(self) -> str:
        host = f"[{self.host}]" if isinstance(self.literal, ipaddress.IPv6Address) else self.host
        return f"{self.scheme}://{host}:{self.port}"

    @property
    def target(self) -> str:
        return self.path + (f"?{self.query}" if self.query else "")


def parse(url: str) -> Url:
    """URL 을 정규화한다. 문법이 틀리면 `OutboundRefused(scheme|userinfo|host|port)`."""
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError as error:
        raise OutboundRefused("host") from error
    scheme = parts.scheme.lower()
    if scheme not in _DEFAULT_PORT:
        raise OutboundRefused("scheme")
    if "@" in parts.netloc:
        raise OutboundRefused("userinfo")
    hostname = parts.hostname or ""
    if not hostname or "%" in parts.netloc:
        raise OutboundRefused("host")
    try:
        port = parts.port
    except ValueError as error:
        raise OutboundRefused("port") from error
    if port == 0:
        raise OutboundRefused("port")
    host, literal = _host(parts.netloc, hostname)
    return Url(
        scheme=scheme,
        host=host,
        port=port or _DEFAULT_PORT[scheme],
        path=parts.path or "/",
        query=parts.query,
        literal=literal,
    )


def _host(netloc: str, hostname: str) -> tuple[str, Ip | None]:
    if netloc.rpartition("@")[2].startswith("["):
        try:
            v6 = ipaddress.IPv6Address(hostname)
        except ValueError as error:
            raise OutboundRefused("host") from error
        return str(v6), v6
    if _DOTTED.fullmatch(hostname):
        v4 = ipaddress.IPv4Address(hostname)
        return str(v4), v4
    name = hostname[:-1] if hostname.endswith(".") else hostname
    labels = name.split(".")
    if _NUMERIC_LABEL.fullmatch(labels[-1]):
        raise OutboundRefused("host")
    try:
        ascii_name = name.encode("idna").decode("ascii").lower()
    except UnicodeError as error:
        raise OutboundRefused("host") from error
    if not all(_LABEL.fullmatch(label) for label in ascii_name.split(".")):
        raise OutboundRefused("host")
    return ascii_name, None


def allowed(ip: Ip) -> bool:
    """허용 계열인가. IPv4 매핑(`::ffff:0:0/96`)은 IPv4 로 풀어 판정한다."""
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if isinstance(ip, ipaddress.IPv4Address):
        return ip.is_global and not ip.is_multicast and not ip.is_reserved
    return (
        ip in _GLOBAL_UNICAST
        and ip.is_global
        and not ip.is_multicast
        and not any(ip in net for net in _TRANSITION)
    )


def check(answer: Sequence[str], *, trusted: bool = False) -> list[Ip]:
    """해석 결과 전부를 판정한다 — 하나라도 허용 계열 밖이면 전부 거부(혼합 DNS).

    빈 답은 해석 실패(`OutboundFailed(resolve, none, dns)` — 재시도), 허용 계열 밖은 거부
    `private_address`. `trusted`(허용 목록 출처)면 계열을 보지 않는다.
    """
    if not answer:
        raise OutboundFailed("resolve", "none", "dns")
    found: list[Ip] = []
    for text in answer:
        try:
            ip = ipaddress.ip_address(text)
        except ValueError as error:  # zone id 가 붙은 링크 로컬 등
            raise OutboundRefused("private_address") from error
        if not trusted and not allowed(ip):
            raise OutboundRefused("private_address")
        found.append(ip)
    return found


def allow_list() -> frozenset[str]:
    """`SANDCORP_KIT["OUTBOUND"]["ALLOW"]` — 사설 주소·http 를 허용할 정확한 출처들(설정에만)."""
    section = cast(dict[str, object], kit_settings().get("OUTBOUND", {}))
    origins = cast(Sequence[str], section.get("ALLOW", ()))
    return frozenset(parse(origin).origin for origin in origins)
