"""감사 요청 IP — 신뢰 프록시(`X-Forwarded-For`)와 저장 형식(spec/modules/audit.md 「요청 IP」).

감사는 추가만 하므로(UPDATE 없음) 탈퇴·삭제 요청 때 IP 를 나중에 지울 수 없다. 그래서 **저장하는
순간**에 줄인다. 한 곳(`store`)에서 줄이고 그 값이 `AuditContext.ip` 에 들어간다 — 기록을 쓰는
쪽(`record_change`·`record_security`)은 문맥의 값을 그대로 쓴다.

설정(`SANDCORP_KIT["AUDIT"]`):
- `TRUSTED_PROXIES`: CIDR 목록. 비어 있으면 `REMOTE_ADDR` 만(기본, 지금 동작).
- `IP_STORAGE`: `raw`(기본) · `truncate`(IPv4 /24 · IPv6 /48) · `hash`(HMAC) · `omit`.
"""

from __future__ import annotations

import hashlib
import hmac
from collections.abc import Mapping, Sequence
from functools import lru_cache
from ipaddress import (
    IPv4Address,
    IPv4Network,
    IPv6Address,
    IPv6Interface,
    IPv6Network,
    ip_address,
    ip_interface,
    ip_network,
)
from typing import cast

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.http import HttpRequest

from sandcorp_kit.core.conf import kit_settings

type Address = IPv4Address | IPv6Address
type Network = IPv4Network | IPv6Network

IP_STORAGE_MODES = ("raw", "truncate", "hash", "omit")
# `AuditEvent.ip` 는 45자(IPv6 표기 최대)다. 해시는 그 안에 들어가게 앞 32자(128비트)만 쓴다.
HASH_LENGTH = 32
_V4_KEEP = 24
_V6_KEEP = 48


def audit_section() -> Mapping[str, object]:
    """`AUDIT` 절. 키가 없으면 빈 절(기본값), dict 가 아니면 설정 오류 — 부재와 오류는 다르다."""
    settings_ = kit_settings()
    if "AUDIT" not in settings_:
        return {}
    value = settings_["AUDIT"]
    if not isinstance(value, Mapping):
        raise ImproperlyConfigured("SANDCORP_KIT['AUDIT'] 는 dict 여야 한다")
    return cast(Mapping[str, object], value)


def ip_storage() -> str:
    """`IP_STORAGE`(기본 `raw`). 모르는 값은 설정 오류 — 기동 때 `kit_audit.E001` 이 잡는다."""
    value = audit_section().get("IP_STORAGE", "raw")
    if not isinstance(value, str) or value not in IP_STORAGE_MODES:
        modes = "·".join(IP_STORAGE_MODES)
        raise ImproperlyConfigured(
            f"SANDCORP_KIT['AUDIT']['IP_STORAGE'] 는 {modes} 중 하나: {value!r}"
        )
    return value


_MAPPED_PREFIX = 96  # `::ffff:0:0/96` — 앞 96비트가 매핑 접두


def _network(item: str) -> Network:
    """CIDR 문자열 → 망. 주소(`_parse`)와 같은 규칙으로 IPv4 매핑 IPv6 망은 IPv4 망으로 본다
    (`::ffff:a.b.c.d/n` → `a.b.c.d/(n-96)`). 접두가 96 보다 짧은 매핑 CIDR 는 IPv4 망으로 옮길 수
    없어 ValueError."""
    text = item.strip()
    interface = ip_interface(text)
    if isinstance(interface, IPv6Interface) and interface.ip.ipv4_mapped is not None:
        if interface.network.prefixlen < _MAPPED_PREFIX:
            raise ValueError(f"IPv4 매핑 CIDR 의 접두 길이는 {_MAPPED_PREFIX} 이상이어야 한다")
        return IPv4Network(
            (interface.ip.ipv4_mapped, interface.network.prefixlen - _MAPPED_PREFIX), strict=False
        )
    return ip_network(text, strict=False)


def parse_proxies(value: object) -> tuple[Network, ...]:
    """`TRUSTED_PROXIES` 값을 망 목록으로. 목록이 아니거나 잘못된 CIDR 가 있으면 설정 오류."""
    if isinstance(value, str) or not isinstance(value, Sequence):
        raise ImproperlyConfigured(
            "SANDCORP_KIT['AUDIT']['TRUSTED_PROXIES'] 는 CIDR 목록이어야 한다"
        )
    found: list[Network] = []
    for item in value:
        try:
            if not isinstance(item, str):
                raise ValueError(item)
            found.append(_network(item))
        except ValueError as exc:
            reason = str(exc) if "매핑" in str(exc) else "CIDR 가 아닌 값"
            raise ImproperlyConfigured(
                f"SANDCORP_KIT['AUDIT']['TRUSTED_PROXIES'] 의 {item!r}: {reason}"
            ) from None
    return tuple(found)


@lru_cache(maxsize=16)
def _lenient_proxies(raw: tuple[str, ...]) -> tuple[Network, ...]:
    found: list[Network] = []
    for item in raw:
        try:
            found.append(_network(item))
        except ValueError:
            continue  # 못 읽는 값은 믿지 않는다(검사가 기동 때 오류로 잡는다)
    return tuple(found)


def trusted_proxies() -> tuple[Network, ...]:
    """읽을 수 있는 신뢰 프록시만. 잘못된 항목은 건너뛴다(덜 믿는 쪽)."""
    try:
        value = audit_section().get("TRUSTED_PROXIES", ())
    except ImproperlyConfigured:
        return ()  # `AUDIT` 형식 오류 — 아무도 믿지 않는다(검사가 기동 때 `kit_audit.E003`)
    if isinstance(value, str) or not isinstance(value, Sequence):
        return ()
    return _lenient_proxies(tuple(item for item in value if isinstance(item, str)))


def _parse(text: str) -> Address | None:
    """주소 문자열 → 주소. 주소가 아니거나 영역 표시(`%`)·포트가 붙었으면 None. IPv4 매핑은 IPv4."""
    try:
        if "%" in text:
            return None
        address = ip_address(text)
    except ValueError:
        return None
    if isinstance(address, IPv6Address) and address.ipv4_mapped is not None:
        return address.ipv4_mapped
    return address


def _trusted(address: Address, proxies: Sequence[Network]) -> bool:
    return any(address.version == net.version and address in net for net in proxies)


def client_ip(request: HttpRequest) -> str:
    """요청의 클라이언트 주소(저장 형식을 적용하기 전).

    신뢰 프록시 목록이 비었거나 `REMOTE_ADDR` 가 그 안이 아니면 `REMOTE_ADDR` 그대로 —
    `X-Forwarded-For` 는 믿지 않는다. 목록 안이면 헤더를 **오른쪽부터** 읽어 신뢰 프록시를
    건너뛴 첫 주소를 쓴다(왼쪽 값은 클라이언트가 위조할 수 있다). 읽을 수 없는 값(빈 값·주소 아님·
    포트가 붙은 값)을 만나면 헤더 전체를 버리고 `REMOTE_ADDR` 로 되돌아간다.
    """
    remote = str(request.META.get("REMOTE_ADDR", ""))
    proxies = trusted_proxies()
    if not proxies:
        return remote
    peer = _parse(remote)
    if peer is None or not _trusted(peer, proxies):
        return remote
    header = str(request.META.get("HTTP_X_FORWARDED_FOR", ""))
    if not header.strip():
        return remote
    for part in reversed(header.split(",")):
        address = _parse(part.strip())
        if address is None:
            return remote
        if not _trusted(address, proxies):
            return str(address)
    return remote


def _truncate(address: Address) -> str:
    keep = _V4_KEEP if address.version == 4 else _V6_KEEP
    return str(ip_network((address, keep), strict=False).network_address)


def _digest(text: str) -> str:
    key = hashlib.sha256(b"sandcorp-kit:audit:ip:" + settings.SECRET_KEY.encode()).digest()
    return hmac.new(key, text.encode(), hashlib.sha256).hexdigest()[:HASH_LENGTH]


def store(raw: str) -> str:
    """`IP_STORAGE` 에 따라 저장할 값. 빈 값은 모든 형식에서 빈 값 — 요청 밖 문맥은 IP 가 없다.

    모르는 형식·`AUDIT` 형식 오류는 시스템 검사가 기동 때 막는다.
    그래도 오면 적게 남기는 쪽(`omit`)으로 닫는다.
    """
    if not raw:
        return ""
    try:
        mode = ip_storage()
    except ImproperlyConfigured:
        return ""
    if mode == "raw":
        return raw
    if mode == "omit":
        return ""
    address = _parse(raw)
    if mode == "truncate":
        # 주소로 읽을 수 없으면 줄일 수도 없다 — 남기지 않는다.
        return "" if address is None else _truncate(address)
    return _digest(raw if address is None else str(address))
