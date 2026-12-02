"""바깥 HTTP 호출(소셜 제공자 토큰·프로필, JWKS)의 전송기 — spec/modules/auth.md 「바깥 호출」.

호출은 모두 관문(`core.outbound`) 전송기를 거친다(core.md 「안전한 외부 HTTP」). 이 모듈은 auth 가
쓰는 `Network`(해석기·연결기)를 바꾸는 시험 이음매와 JWKS 전송기·JSON 읽기만 둔다 —
시험은 `use_network(FakeNetwork(...).network)` 로 바꾸고 실네트워크를 쓰지 않는다.
"""

from __future__ import annotations

from contextlib import AbstractContextManager
from typing import cast

from sandcorp_kit.core.outbound import (
    Limits,
    Network,
    OutboundRefused,
    Reply,
    Transmitter,
    configured,
    parse,
    public,
)
from sandcorp_kit.core.override import Override

_network: Override[Network] = Override()


def network() -> Network | None:
    """auth 의 바깥 호출이 쓸 `Network`. 바꾸지 않았으면 None(관문 기본 — 실네트워크)."""
    return _network.current()


def use_network(value: Network) -> AbstractContextManager[Network]:
    return _network.use(value)


def _origin(url: str) -> str | None:
    try:
        return parse(url).origin
    except OutboundRefused:
        return None


def jwks_transmitter(url: str, issuer: str) -> Transmitter:
    """JWKS 받기 — `url` 이 issuer 와 같은 출처면 그 출처 `configured`(자격증명 없음), 다르면
    `public`. 한도는 둘 다 `Limits.METADATA`."""
    origin = _origin(url)
    if origin is not None and origin == _origin(issuer):
        return configured(
            f"auth.jwks/{origin}", origins=[origin], limits=Limits.METADATA, network=network()
        )
    return public(Limits.METADATA, network=network())


def discovery_transmitter(url: str, issuer: str) -> Transmitter:
    """OIDC 발견 문서 받기 — issuer 출처 `configured`(자격증명 없음), 한도 `Limits.METADATA`.
    발견 문서는 issuer 와 같은 출처에서만 받는다(출처가 다르면 관문이 거부)."""
    origin = _origin(issuer)
    return configured(
        f"auth.discovery/{origin}",
        origins=[origin] if origin is not None else [],
        limits=Limits.METADATA,
        network=network(),
    )


def read_json(reply: Reply) -> dict[str, object]:
    """200 과 JSON 객체만 받는다. 상태·모양이 틀리면 `ValueError`, JSON 형식 오류는 관문의
    `OutboundFailed(decode)`."""
    if reply.status != 200:
        raise ValueError(f"상태 {reply.status}")
    payload: object = reply.json()
    if not isinstance(payload, dict):
        raise ValueError("응답이 객체가 아니다")
    return cast(dict[str, object], payload)
