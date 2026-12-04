"""`DistributedLock` 계약 — db·memory·redis 가 같은 묶음을 통과한다(#168).

상호 배제·만료·남의 잠금 해제 불가. 동시성은 실제 스레드(와 PG·MySQL 의 실제 연결, Redis)로 돌고
장벽으로 맞춘다. 만료는 실제 짧은 TTL 을 사건(잡힘)으로 기다린다 — sleep 이 아니다.
"""

from __future__ import annotations

import threading
import uuid
from collections.abc import Iterator

import pytest

from sandcorp_kit.core.state import DistributedLock, LockHandle, make_lock
from sandcorp_kit.core.state.ports import acquire_within
from tests.state_backends import ALL_BACKENDS, manual_clock, race, redis_url, skip_reason

pytestmark = pytest.mark.django_db  # db 백엔드가 별도 연결을 연다(허용 표시가 필요하다)


@pytest.fixture(params=ALL_BACKENDS)
def lock(request: pytest.FixtureRequest) -> Iterator[DistributedLock]:
    backend = str(request.param)
    reason = skip_reason(backend)
    if reason:
        pytest.skip(reason)
    made = make_lock(backend, redis_url=redis_url(), namespace=f"t{uuid.uuid4().hex[:8]}")
    yield made
    flush = getattr(made, "flush", None)
    if flush is not None:
        flush()


def _name() -> str:
    return f"job:{uuid.uuid4().hex[:8]}"


def test_a_held_lock_excludes_others_until_released(lock: DistributedLock) -> None:
    name = _name()
    first = lock.acquire(name, ttl=30)
    assert first is not None
    assert lock.acquire(name, ttl=30) is None
    assert lock.release(first) is True
    again = lock.acquire(name, ttl=30)
    assert again is not None
    assert lock.release(again)


def test_different_names_do_not_exclude_each_other(lock: DistributedLock) -> None:
    a, b = lock.acquire(_name(), ttl=30), lock.acquire(_name(), ttl=30)
    assert a is not None and b is not None
    assert lock.release(a) and lock.release(b)


def test_only_the_owner_can_release(lock: DistributedLock) -> None:
    name = _name()
    mine = lock.acquire(name, ttl=30)
    assert mine is not None
    assert lock.release(LockHandle(name, "someone-else")) is False
    assert lock.release(LockHandle(_name(), mine.token)) is False
    assert lock.acquire(name, ttl=30) is None  # 남의 해제 시도가 잠금을 풀지 못했다
    assert lock.release(mine) is True
    assert lock.release(mine) is False  # 이미 풀렸다


def test_an_expired_lock_passes_to_the_next_owner_and_the_old_handle_cannot_release_it(
    lock: DistributedLock, request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    name = _name()
    # memory 잠금은 프로세스 안 단조 시계라 가짜로 돌려 만료를 기다리지 않는다.
    # db(자문 잠금+타이머)·redis 는 실제 시간이다 — 만료(사건)를 기다린다.
    fake = request.node.callspec.params["lock"] == "memory"
    with manual_clock(monkeypatch, lock, fake=fake):
        old = lock.acquire(name, ttl=0.2)
        assert old is not None
        assert lock.acquire(name, ttl=30) is None
        new = acquire_within(lock, name, ttl=30, wait=5)
        assert new is not None and new.token != old.token
        assert lock.release(old) is False  # 만료된 옛 주인은 새 주인의 잠금을 못 푼다
        assert lock.acquire(name, ttl=30) is None
        assert lock.release(new) is True


def test_held_releases_on_exit_and_yields_none_when_contended(lock: DistributedLock) -> None:
    name = _name()
    with lock.held(name, ttl=30) as handle:
        assert handle is not None
        with lock.held(name, ttl=30) as other:
            assert other is None
    again = lock.acquire(name, ttl=30)
    assert again is not None
    assert lock.release(again)


def test_held_waits_for_a_release_by_another_thread(lock: DistributedLock) -> None:
    name = _name()
    first = lock.acquire(name, ttl=30)
    assert first is not None
    taken = threading.Event()
    got: list[LockHandle | None] = []

    def waiter() -> None:
        try:
            with lock.held(name, ttl=30, wait=5) as handle:
                got.append(handle)
                taken.set()
        finally:
            from django.db import connections

            connections.close_all()

    thread = threading.Thread(target=waiter)
    thread.start()
    assert lock.release(first)
    assert taken.wait(10)
    thread.join()
    assert got[0] is not None


@pytest.mark.django_db(transaction=True)
def test_concurrent_acquire_has_exactly_one_owner(lock: DistributedLock) -> None:
    name = _name()
    handles = race(8, lambda i: lock.acquire(name, ttl=30) or "none")
    owners = [h for h in handles if isinstance(h, LockHandle)]
    assert len(owners) == 1
    assert lock.acquire(name, ttl=30) is None
    assert lock.release(owners[0])
