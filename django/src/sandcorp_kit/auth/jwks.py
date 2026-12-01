"""JWKS 캐시 — authkit `tokens.JwksCache`(J1–J5) 이식(출처: sandcorp-auth `clients/python`).

- 비었거나 `ttl` 보다 오래되면 받는다.
- 모르는 `kid` 면 곧바로 한 번 더 받되 `min_refetch` 에 한 번까지.
- 받기에 실패하면 옛 키를 그대로 쓰고 `min_refetch` 동안 다시 받지 않는다.
- 받기에 성공하면 캐시 전체를 바꾼다(JWKS 에서 빠진 키는 여기서도 빠진다).

authkit 과 다른 점: EdDSA 에 더해 RS256(구글·키트 ID 토큰)도 받는다. 시각은 코어 `now()`.
"""

from __future__ import annotations

import threading

import jwt

from sandcorp_kit.auth.outbound import Outbound, send_json
from sandcorp_kit.core.clock import now

TTL_SECONDS = 600
MIN_REFETCH_SECONDS = 60
# kty·crv → alg. 이 표 밖의 키는 버린다.
_KEY_ALGS: dict[tuple[object, object], str] = {("RSA", None): "RS256", ("OKP", "Ed25519"): "EdDSA"}


class JwksCache:
    def __init__(
        self,
        url: str,
        *,
        ttl: float = TTL_SECONDS,
        min_refetch: float = MIN_REFETCH_SECONDS,
    ) -> None:
        if not url.startswith(("https://", "http://")):
            raise ValueError("JWKS 주소는 http(s) 여야 한다")
        self.url = url
        self._ttl = ttl
        self._min_refetch = min_refetch
        self._lock = threading.Lock()
        self._keys: dict[str, jwt.PyJWK] = {}
        self._fetched_at: float | None = None
        self._failed_at: float | None = None
        self._unknown_kid_at: float | None = None

    def key_for(self, kid: str) -> jwt.PyJWK | None:
        with self._lock:
            at = now().timestamp()
            stale = self._fetched_at is None or at - self._fetched_at >= self._ttl
            if stale and not self._within(self._failed_at, at):
                self._refresh(at)
            elif kid not in self._keys and not self._within(self._unknown_kid_at, at):
                self._unknown_kid_at = at
                self._refresh(at)
            return self._keys.get(kid)

    def _within(self, moment: float | None, at: float) -> bool:
        return moment is not None and at - moment < self._min_refetch

    def _refresh(self, at: float) -> None:
        try:
            keys = usable_keys(send_json(Outbound("GET", self.url, {"Accept": "application/json"})))
        except Exception:  # 네트워크·JSON·모양 실패: 가진 키로 계속 검증한다(J4)
            self._failed_at = at
            return
        self._keys = keys
        self._fetched_at = at
        self._failed_at = None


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


_caches: dict[str, JwksCache] = {}
_caches_lock = threading.Lock()


def jwks_cache(url: str) -> JwksCache:
    """프로세스마다 주소 하나에 캐시 하나."""
    with _caches_lock:
        cache = _caches.get(url)
        if cache is None:
            cache = _caches[url] = JwksCache(url)
        return cache


def clear_jwks_caches() -> None:
    with _caches_lock:
        _caches.clear()
