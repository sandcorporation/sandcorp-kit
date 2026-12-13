"""OIDC 발견 문서 — 설정 발급자의 `/.well-known/openid-configuration`(auth.md 「설정 OIDC 제공자」).

authorize·token 끝점과 `jwks_uri`, ID 토큰 서명 알고리즘 목록을 읽는다. 받기는 관문 전송기
(issuer 출처 `configured`, 한도 `METADATA`). 성공한 문서는 `TTL_SECONDS` 동안 캐시하고,
받기·모양·issuer 검사에 실패하면 닫힌다(`DiscoveryFailed` — 로그인 거부). 실패는
`MIN_REFETCH_SECONDS` 동안 다시 받지 않는다(실패한 발급자를 매 요청마다 두드리지 않는다).
문서의 `issuer` 는 설정의 issuer 와 글자 그대로 같아야 한다(끝 슬래시 정규화 없음).
"""

from __future__ import annotations

import threading
from collections.abc import Mapping
from dataclasses import dataclass

from sandcorp_kit.auth.outbound import discovery_transmitter, read_json
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.outbound import OutboundRefused, parse
from sandcorp_kit.core.outbound.address import allow_list

TTL_SECONDS = 600
MIN_REFETCH_SECONDS = 60
WELL_KNOWN = "/.well-known/openid-configuration"


class DiscoveryFailed(Exception):
    """발견 문서를 못 받았거나 믿을 수 없다 — 로그인은 닫힌 쪽으로 간다."""


@dataclass(frozen=True, slots=True)
class Discovery:
    issuer: str
    authorization_endpoint: str
    token_endpoint: str
    jwks_uri: str
    # `id_token_signing_alg_values_supported`. 필드가 없으면 `None`, 목록이 아니면 빈 값.
    id_token_algs: tuple[str, ...] | None = None
    # `end_session_endpoint`(RP-Initiated Logout). 없거나 문자열이 아니거나 https 가 아니면(개발은
    # `OUTBOUND.ALLOW` 출처만 http) 빈 값 — 이 때문에 발견이 실패하지는 않는다.
    end_session_endpoint: str = ""


def discovery_url(issuer: str) -> str:
    """OIDC Discovery 4: issuer 끝의 `/` 는 떼고 붙인다(주소 만들기에만 — 비교는 글자 그대로)."""
    return issuer.rstrip("/") + WELL_KNOWN


_lock = threading.Lock()
_ok: dict[str, tuple[float, Discovery]] = {}
_failed: dict[str, float] = {}


def discover(issuer: str) -> Discovery:
    """캐시를 보고, 없으면 받는다. 받기는 잠금 밖에서 한다(느린 발급자가 다른 발급자의 로그인을
    막지 않게) — 잠금은 캐시 읽기·저장에만 쥔다."""
    at = now().timestamp()
    with _lock:
        hit = _ok.get(issuer)
        if hit is not None and at - hit[0] < TTL_SECONDS:
            return hit[1]
        failed = _failed.get(issuer)
        if failed is not None and at - failed < MIN_REFETCH_SECONDS:
            raise DiscoveryFailed("발견 문서를 받지 못한 지 얼마 안 됐다")
    try:
        document = _fetch(issuer)
    except DiscoveryFailed:
        with _lock:
            _ok.pop(issuer, None)
            _failed[issuer] = at
        raise
    with _lock:
        _ok[issuer] = (at, document)
        _failed.pop(issuer, None)
    return document


def _fetch(issuer: str) -> Discovery:
    url = discovery_url(issuer)
    try:
        reply = discovery_transmitter(url, issuer).fetch(
            url, headers={"Accept": "application/json"}
        )
        body = read_json(reply)
    except Exception as error:  # 관문 거부·실패, 상태·JSON·모양 실패 — 모두 닫는다
        raise DiscoveryFailed("발견 문서를 받지 못했다") from error
    if body.get("issuer") != issuer:
        raise DiscoveryFailed("발견 문서의 issuer 가 설정과 다르다")
    fields = [body.get(k) for k in ("authorization_endpoint", "token_endpoint", "jwks_uri")]
    if not all(isinstance(v, str) and v for v in fields):
        raise DiscoveryFailed("발견 문서에 필수 끝점이 없다")
    authorize, token, jwks = (str(v) for v in fields)
    allowed = allow_list()
    for endpoint in (authorize, token, jwks):
        try:
            found = parse(endpoint)
        except OutboundRefused as error:
            raise DiscoveryFailed("발견 문서의 끝점 주소가 틀렸다") from error
        # https 만. http 는 설정(`OUTBOUND.ALLOW`)이 그 출처를 열어 둔 개발 환경에서만.
        if found.scheme != "https" and found.origin not in allowed:
            raise DiscoveryFailed("발견 문서의 끝점이 https 가 아니다")
    return Discovery(issuer, authorize, token, jwks, _algs(body), _end_session(body, allowed))


def _end_session(body: Mapping[str, object], allowed: frozenset[str]) -> str:
    value = body.get("end_session_endpoint")
    if not isinstance(value, str) or not value:
        return ""
    try:
        found = parse(value)
    except OutboundRefused:
        return ""
    return value if found.scheme == "https" or found.origin in allowed else ""


def _algs(body: Mapping[str, object]) -> tuple[str, ...] | None:
    values = body.get("id_token_signing_alg_values_supported")
    if values is None:
        return None
    if not isinstance(values, list):
        return ()
    return tuple(v for v in values if isinstance(v, str))


def clear_discovery_cache() -> None:
    with _lock:
        _ok.clear()
        _failed.clear()
