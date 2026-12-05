"""`KitCache` 계약 — db·memory·redis 가 같은 묶음을 통과한다(#168).

값·TTL·한도 카운터의 원자 증가. TTL 은 백엔드 실시간이라 짧은 TTL 이 지나는 사건(키가 사라짐)을
기다린다 — 고정 sleep 이 아니다. 카운터 동시성은 실제 스레드와 장벽.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator

import pytest

from sandcorp_kit.core.state import KitCache, make_cache
from tests.state_backends import ALL_BACKENDS, manual_clock, pass_time, race, redis_url, skip_reason


@pytest.fixture(params=ALL_BACKENDS)
def cache(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Iterator[KitCache]:
    backend = str(request.param)
    reason = skip_reason(backend)
    if reason:
        pytest.skip(reason)
    made = make_cache(backend, redis_url=redis_url(), namespace=f"t{uuid.uuid4().hex[:8]}")
    # db·memory 는 같은 프로세스 안 캐시라 시계를 가짜로 돌린다(TTL 을 기다리지 않는다).
    # Redis 는 서버 시계다.
    with manual_clock(monkeypatch, made, fake=backend != "redis"):
        yield made
    flush = getattr(made, "flush", None)
    if flush is not None:
        flush()


def test_set_get_delete(cache: KitCache) -> None:
    assert cache.get("k") is None
    cache.set("k", "값", ttl=30)
    assert cache.get("k") == "값"
    cache.set("k", "다른", ttl=30)
    assert cache.get("k") == "다른"
    cache.delete("k")
    assert cache.get("k") is None
    cache.delete("k")  # 없는 키를 지워도 오류가 아니다


def test_add_only_sets_when_absent(cache: KitCache) -> None:
    assert cache.add("k", "first", ttl=30) is True
    assert cache.add("k", "second", ttl=30) is False
    assert cache.get("k") == "first"


def test_a_value_expires_after_its_ttl_and_add_works_again(cache: KitCache) -> None:
    cache.set("k", "v", ttl=0.15)
    assert pass_time(cache, 0.15, lambda: cache.get("k") is None)
    assert cache.add("k", "again", ttl=30) is True
    assert cache.get("k") == "again"


def test_incr_counts_from_one_and_the_window_resets_after_ttl(cache: KitCache) -> None:
    assert [cache.incr("limit", ttl=0.3) for _ in range(3)] == [1, 2, 3]
    assert cache.get("limit") == "3"
    assert pass_time(cache, 0.3, lambda: cache.get("limit") is None)
    assert cache.incr("limit", ttl=30) == 1


def test_incr_does_not_extend_the_window(cache: KitCache) -> None:
    """키가 새로 생길 때만 TTL 을 건다 — 계속 올려도 창이 밀리지 않는다(고정 창)."""
    cache.incr("limit", ttl=0.3)
    for _ in range(3):
        cache.incr("limit", ttl=30)
    assert pass_time(cache, 0.3, lambda: cache.get("limit") is None)


@pytest.mark.django_db(transaction=True)
def test_concurrent_incr_loses_no_update(cache: KitCache) -> None:
    threads, rounds = 8, 25
    seen = race(threads, lambda i: [cache.incr("limit", ttl=30) for _ in range(rounds)])
    values = sorted(v for batch in seen for v in batch)
    assert values == list(range(1, threads * rounds + 1))  # 모두 다른 값, 빠짐·겹침 없음
    assert cache.get("limit") == str(threads * rounds)


@pytest.mark.django_db(transaction=True)
def test_concurrent_add_has_exactly_one_winner(cache: KitCache) -> None:
    won = race(8, lambda i: cache.add("once", f"by-{i}", ttl=30))
    assert won.count(True) == 1


def test_incr_by_adds_the_amount_and_a_negative_one_takes_it_back(cache: KitCache) -> None:
    assert cache.incr("limit", ttl=30, by=5) == 5
    assert cache.incr("limit", ttl=30, by=2) == 7
    assert cache.incr("limit", ttl=30, by=-5) == 2
    assert cache.get("limit") == "2"
