"""상태 백엔드 — 포트 셋을 설정(`KIT_STATE_BACKEND`)에 따라 내준다.

    from sandcorp_kit.core import state
    state.refresh_store()   # RefreshTokenStore
    state.distributed_lock()  # DistributedLock
    state.kit_cache()       # KitCache

키트 코드는 백엔드 클래스를 직접 부르지 않고 이 함수만 거친다 — 입구가 달라도(HTTP·관리 명령·
워커) 같은 포트를 지난다. 백엔드 모듈은 처음 쓸 때 읽는다(redis 패키지가 없어도 db·memory 는 돈다).
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import cast

from sandcorp_kit.core.state import conf
from sandcorp_kit.core.state.ports import (
    DistributedLock,
    FamilyInfo,
    FamilySpec,
    KitCache,
    LockHandle,
    Outcome,
    Presentation,
    RefreshTokenStore,
)

__all__ = [
    "DistributedLock",
    "FamilyInfo",
    "FamilySpec",
    "KitCache",
    "LockHandle",
    "Outcome",
    "Presentation",
    "RefreshTokenStore",
    "distributed_lock",
    "kit_cache",
    "make_refresh_store",
    "refresh_store",
    "reset",
]

_instances: dict[tuple[str, str, str], object] = {}
_guard = threading.Lock()


def make_refresh_store(backend: str, *, redis_url: str = "") -> RefreshTokenStore:
    """백엔드 이름으로 새 구현을 만든다(시험·점검용). 보통은 `refresh_store()`."""
    if backend == "db":
        from sandcorp_kit.core.state.db import DbRefreshTokenStore

        return DbRefreshTokenStore()
    raise NotImplementedError(backend)


def _cached[T](port: str, backend: str, make: Callable[[], T]) -> T:
    url = conf.redis_url() if backend == "redis" else ""
    key = (port, backend, url)
    with _guard:
        found = _instances.get(key)
        if found is None:
            found = _instances[key] = make()
        return cast(T, found)


def refresh_store() -> RefreshTokenStore:
    backend = conf.backend_for("refresh")
    return _cached(
        "refresh", backend, lambda: make_refresh_store(backend, redis_url=conf.redis_url())
    )


def distributed_lock() -> DistributedLock:
    raise NotImplementedError


def kit_cache() -> KitCache:
    raise NotImplementedError


def reset() -> None:
    """만든 구현을 버린다(시험이 설정을 바꾼 뒤·memory 상태를 비울 때)."""
    with _guard:
        _instances.clear()
