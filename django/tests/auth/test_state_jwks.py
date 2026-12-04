"""JWKS 캐시가 상태 백엔드의 `KitCache` 를 쓴다(#168) — 같은 동작을 db·memory·redis 로.

프로세스가 둘인 것은 `state.reset()` 으로 흉내 낸다(새 `KitCache` 객체, 같은 redis). redis 는 앞
프로세스가 받은 키를 그대로 쓰고, db·memory 는 프로세스 안이라 처음부터 다시 받는다.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from django.test import override_settings

from sandcorp_kit.auth.jwks import JwksCache, clear_jwks_caches
from sandcorp_kit.auth.outbound import use_network
from sandcorp_kit.auth.testing import FakeIssuer
from sandcorp_kit.core import state
from sandcorp_kit.core.clock import FixedClock, use_clock
from tests.state_backends import ALL_BACKENDS, redis_url, skip_reason

ISS = "https://idp.academy.test"
JWKS = "https://idp.academy.test/.well-known/jwks.json"


@pytest.fixture(params=ALL_BACKENDS)
def backend(request: pytest.FixtureRequest) -> Iterator[str]:
    name = str(request.param)
    reason = skip_reason(name)
    if reason:
        pytest.skip(reason)
    state.reset()
    with override_settings(
        KIT_STATE_BACKEND=name,
        KIT_STATE_REDIS_URL=redis_url(),
        KIT_STATE_REDIS_PREFIX=f"t{uuid.uuid4().hex[:8]}",
    ):
        yield name
        clear_jwks_caches()
        flush = getattr(state.kit_cache(), "flush", None)
        if flush is not None:
            flush()
    state.reset()


@pytest.fixture
def clock() -> Iterator[FixedClock]:
    with use_clock(FixedClock(datetime(2026, 3, 1, 9, 0, tzinfo=UTC))) as fixed:
        yield fixed  # type: ignore[misc]


@pytest.fixture
def idp(backend: str, clock: FixedClock) -> Iterator[FakeIssuer]:
    issuer = FakeIssuer(ISS, JWKS, audience="https://api.academy.test/api")
    with use_network(issuer.network):
        yield issuer


def fetches(idp: FakeIssuer) -> int:
    return len(idp.net.resolved)  # 받기를 시도할 때마다 이름을 한 번 푼다


def test_keys_are_fetched_once_then_served_from_the_cache(idp: FakeIssuer) -> None:
    cache = JwksCache(JWKS, issuer=ISS)
    assert cache.key_for(idp.kid) is not None
    assert cache.key_for(idp.kid) is not None
    assert fetches(idp) == 1


def test_an_unknown_kid_refetches_at_most_once_per_window(
    idp: FakeIssuer, clock: FixedClock
) -> None:
    cache = JwksCache(JWKS, issuer=ISS)
    assert cache.key_for(idp.kid) is not None
    assert cache.key_for("nope") is None  # 곧바로 한 번 더 받는다
    assert cache.key_for("nope") is None  # 60초 안은 받지 않는다
    assert fetches(idp) == 2
    clock.advance(61)
    assert cache.key_for("nope") is None
    assert fetches(idp) == 3


def test_a_failed_refetch_keeps_the_old_keys_and_backs_off(
    idp: FakeIssuer, clock: FixedClock
) -> None:
    cache = JwksCache(JWKS, issuer=ISS)
    assert cache.key_for(idp.kid) is not None
    idp.serving = False
    clock.advance(601)  # 만료
    assert cache.key_for(idp.kid) is not None  # 받기에 실패해도 옛 키
    assert cache.key_for(idp.kid) is not None  # 실패 뒤 60초는 다시 받지 않는다
    assert fetches(idp) == 2


def test_a_second_process_shares_the_keys_only_on_a_shared_backend(
    backend: str, idp: FakeIssuer
) -> None:
    assert JwksCache(JWKS, issuer=ISS).key_for(idp.kid) is not None
    state.reset()  # 다른 프로세스: 새 캐시 객체
    assert JwksCache(JWKS, issuer=ISS).key_for(idp.kid) is not None
    assert fetches(idp) == (1 if backend == "redis" else 2)


def test_clear_drops_the_shared_state(idp: FakeIssuer) -> None:
    JwksCache(JWKS, issuer=ISS).key_for(idp.kid)
    clear_jwks_caches()
    JwksCache(JWKS, issuer=ISS).key_for(idp.kid)
    assert fetches(idp) == 2


def test_a_broken_cached_value_is_treated_as_empty(backend: str, idp: FakeIssuer) -> None:
    cache = JwksCache(JWKS, issuer=ISS)
    cache.key_for(idp.kid)
    state.kit_cache().set(cache._cache_key, "{not json", ttl=60)
    assert cache.key_for(idp.kid) is not None
    assert fetches(idp) == 2
