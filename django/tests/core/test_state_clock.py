"""상태 백엔드 시험의 가짜 시계(`tests/state_backends.py`, #192) — 만료를 기다리지 않는다."""

from __future__ import annotations

import time

import pytest

from sandcorp_kit.core.state import make_cache, make_lock
from sandcorp_kit.core.state.ports import acquire_within
from tests.state_backends import ManualClock, manual_clock, pass_time


def test_manual_clock_moves_only_when_told_and_sleep_advances_it() -> None:
    clock = ManualClock()
    start = clock.monotonic()

    clock.advance(2.5)
    clock.sleep(0.5)

    assert clock.monotonic() - start == 3.0


def test_a_memory_ttl_passes_without_waiting(monkeypatch: pytest.MonkeyPatch) -> None:
    cache = make_cache("memory")
    started = time.monotonic()
    with manual_clock(monkeypatch, cache, fake=True):
        cache.set("k", "v", ttl=60)
        assert cache.get("k") == "v"
        assert pass_time(cache, 61, lambda: cache.get("k") is None)
    assert time.monotonic() - started < 1


def test_waiting_for_an_expired_lock_costs_no_real_time(monkeypatch: pytest.MonkeyPatch) -> None:
    lock = make_lock("memory")
    started = time.monotonic()
    with manual_clock(monkeypatch, lock, fake=True):
        old = lock.acquire("n", ttl=30)
        assert old is not None
        new = acquire_within(lock, "n", ttl=30, wait=60)  # 시계가 흘러 만료를 본다
        assert new is not None and new.token != old.token
    assert time.monotonic() - started < 1


def test_without_a_fake_clock_the_real_one_is_used(monkeypatch: pytest.MonkeyPatch) -> None:
    cache = make_cache("memory")
    with manual_clock(monkeypatch, cache, fake=False) as clock:
        assert clock is None
        cache.set("k", "v", ttl=0.05)
        assert pass_time(cache, 0.05, lambda: cache.get("k") is None, limit=3)
