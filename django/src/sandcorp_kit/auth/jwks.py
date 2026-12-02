"""JWKS 캐시 — authkit `tokens.JwksCache`(J1–J5) 이식.

- 비었거나 `ttl` 보다 오래되면 받는다.
- 모르는 `kid` 면 곧바로 한 번 더 받되 `min_refetch` 에 한 번까지.
- 받기에 실패하면 옛 키를 그대로 쓰고 `min_refetch` 동안 다시 받지 않는다.
- 받기에 성공하면 캐시 전체를 바꾼다(JWKS 에서 빠진 키는 여기서도 빠진다).

상태(받은 키·시각)는 `core.state.kit_cache()` 에 JSON 으로 둔다 — 백엔드가 redis 면 프로세스가 나눈다.

authkit 과 다른 점: EdDSA 에 더해 RS256(구글·키트 ID 토큰)도 받는다. 시각은 코어 `now()`. 받기는
관문 전송기(`auth.outbound.jwks_transmitter` — issuer 와 같은 출처면 `configured`, 다르면 `public`).
"""

from __future__ import annotations

import hashlib
import json
import threading
from dataclasses import asdict, dataclass, field
from typing import cast

import jwt

from sandcorp_kit.auth.outbound import jwks_transmitter, read_json
from sandcorp_kit.core import state
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.state import KitCache

TTL_SECONDS = 600
STATE_TTL_SECONDS = (
    30 * 24 * 3600
)  # 공유 캐시가 상태를 들고 있는 한도(받기 실패 때 옛 키를 쓰는 기간)
MIN_REFETCH_SECONDS = 60
# kty·crv → alg. 이 표 밖의 키는 버린다.
_KEY_ALGS: dict[tuple[object, object], str] = {("RSA", None): "RS256", ("OKP", "Ed25519"): "EdDSA"}


@dataclass(slots=True)
class _State:
    """공유 캐시에 JSON 으로 두는 한 JWKS 의 상태. 시각은 코어 `now()` 의 초(타임스탬프)."""

    keys: list[dict[str, object]] = field(default_factory=list)
    fetched_at: float | None = None
    failed_at: float | None = None
    unknown_kid_at: float | None = None


_touched: set[str] = set()  # 이 프로세스가 건드린 캐시 키 — 시험이 `clear_jwks_caches` 로 지운다


class JwksCache:
    """JWKS 한 곳의 캐시. 상태는 상태 백엔드의 `KitCache`(`KIT_STATE_BACKEND`)에 둔다 — db·memory 는
    프로세스 안, redis 는 프로세스가 나눈다. 스레드 사이 단일 비행만 프로세스 잠금으로 지킨다."""

    def __init__(
        self,
        url: str,
        *,
        issuer: str = "",
        ttl: float = TTL_SECONDS,
        min_refetch: float = MIN_REFETCH_SECONDS,
    ) -> None:
        if not url.startswith(("https://", "http://")):
            raise ValueError("JWKS 주소는 http(s) 여야 한다")
        self.url = url
        self.issuer = issuer
        self._ttl = ttl
        self._min_refetch = min_refetch
        self._lock = threading.Lock()
        self._cache_key = "jwks:" + hashlib.sha256(f"{url}\n{issuer}".encode()).hexdigest()[:32]
        self._parsed: tuple[str, dict[str, jwt.PyJWK]] | None = None

    def key_for(self, kid: str) -> jwt.PyJWK | None:
        with self._lock:
            at = now().timestamp()
            shared = state.kit_cache()
            current = self._load(shared)
            keys = self._keys(current)
            stale = current.fetched_at is None or at - current.fetched_at >= self._ttl
            if stale and not self._within(current.failed_at, at):
                current, keys = self._refresh(shared, current, keys, at)
            elif kid not in keys and not self._within(current.unknown_kid_at, at):
                current.unknown_kid_at = at
                current, keys = self._refresh(shared, current, keys, at)
            return keys.get(kid)

    def forget(self) -> None:
        state.kit_cache().delete(self._cache_key)
        self._parsed = None

    def _within(self, moment: float | None, at: float) -> bool:
        return moment is not None and at - moment < self._min_refetch

    def _load(self, shared: KitCache) -> _State:
        _touched.add(self._cache_key)
        raw = shared.get(self._cache_key)
        if raw is None:
            return _State()
        try:
            data = json.loads(raw)
            return _State(
                keys=list(data["keys"]),
                fetched_at=data["fetched_at"],
                failed_at=data["failed_at"],
                unknown_kid_at=data["unknown_kid_at"],
            )
        except (ValueError, KeyError, TypeError):
            return _State()  # 깨진 값은 빈 캐시로 본다 — 다시 받는다

    def _keys(self, current: _State) -> dict[str, jwt.PyJWK]:
        text = json.dumps(current.keys, sort_keys=True)
        if self._parsed is None or self._parsed[0] != text:
            self._parsed = (text, usable_keys({"keys": current.keys}))
        return self._parsed[1]

    def _store(self, shared: KitCache, current: _State) -> None:
        shared.set(self._cache_key, json.dumps(asdict(current)), ttl=STATE_TTL_SECONDS)

    def _refresh(
        self, shared: KitCache, current: _State, keys: dict[str, jwt.PyJWK], at: float
    ) -> tuple[_State, dict[str, jwt.PyJWK]]:
        try:
            transmitter = jwks_transmitter(self.url, self.issuer)
            reply = transmitter.fetch(self.url, headers={"Accept": "application/json"})
            document = read_json(reply)
            fresh = usable_keys(document)
        except Exception:  # 관문 거부·실패, 상태·JSON·모양 실패: 가진 키로 계속 검증한다(J4)
            current.failed_at = at
            self._store(shared, current)
            return current, keys
        current.keys = [
            jwk
            for jwk in cast(dict[str, list[dict[str, object]]], document)["keys"]
            if isinstance(jwk, dict) and jwk.get("kid") in fresh
        ]
        current.fetched_at = at
        current.failed_at = None
        self._store(shared, current)
        return current, fresh


def usable_keys(document: object) -> dict[str, jwt.PyJWK]:
    """서명용 RSA(RS256)·OKP Ed25519(EdDSA) 키만. `{"keys": [...]}` 가 아니면 `ValueError`."""
    if not isinstance(document, dict) or not isinstance(document.get("keys"), list):
        raise ValueError("JWK 집합이 아니다")
    keys: dict[str, jwt.PyJWK] = {}
    for jwk in document["keys"]:
        if not isinstance(jwk, dict) or not isinstance(jwk.get("kid"), str):
            continue
        alg = _KEY_ALGS.get((jwk.get("kty"), jwk.get("crv")))
        if alg is None or jwk.get("alg", alg) != alg or jwk.get("use", "sig") != "sig":
            continue
        try:
            keys[jwk["kid"]] = jwt.PyJWK(dict(jwk), algorithm=alg)
        except jwt.PyJWTError:
            continue
    return keys


_caches: dict[tuple[str, str], JwksCache] = {}
_caches_lock = threading.Lock()


def jwks_cache(url: str, *, issuer: str = "") -> JwksCache:
    """프로세스마다 (주소, issuer) 하나에 캐시 하나. `issuer` 는 전송기 고르기에만 쓴다."""
    with _caches_lock:
        cache = _caches.get((url, issuer))
        if cache is None:
            cache = _caches[(url, issuer)] = JwksCache(url, issuer=issuer)
        return cache


def clear_jwks_caches() -> None:
    """이 프로세스가 만든 JWKS 캐시와 그 공유 상태를 모두 비운다(시험·키 재설정용)."""
    with _caches_lock:
        _caches.clear()
        shared = state.kit_cache()
        for key in _touched:
            shared.delete(key)
        _touched.clear()
