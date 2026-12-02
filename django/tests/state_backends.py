"""상태 백엔드 계약 시험의 공용 도우미 — 같은 묶음을 백엔드마다 매개변수로 돌린다.

백엔드가 쓸 수 없는 환경(SQLite 의 db 동시성, Redis 서버 없음)은 `skip_reason` 이 이유를 준다.
"""

from __future__ import annotations

import os
import threading
from collections.abc import Callable

from django.db import connection, connections

ALL_BACKENDS = ["db", "memory", "redis"]
REFRESH_BACKENDS = ALL_BACKENDS


def redis_url() -> str:
    """시험용 Redis 주소(CI 서비스 컨테이너·로컬 컨테이너). 없으면 redis 시험은 건너뛴다."""
    return os.environ.get("KIT_TEST_REDIS_URL", "")


def skip_reason(backend: str, *, concurrent: bool = False) -> str | None:
    if backend == "redis" and not redis_url():
        return "KIT_TEST_REDIS_URL 이 없다(Redis 서버 없음)"
    if backend == "db" and concurrent and connection.vendor == "sqlite":
        return "행 잠금은 서버 DB 에서만 시험한다"
    return None


def race[T](count: int, work: Callable[[int], T]) -> list[T]:
    """스레드 `count` 개를 장벽에서 만나게 한 뒤 동시에 `work(i)` 를 부른다 — 결과는 i 순서."""
    barrier = threading.Barrier(count)
    results: list[T | None] = [None] * count
    errors: list[BaseException] = []

    def run(index: int) -> None:
        barrier.wait()
        try:
            results[index] = work(index)
        except BaseException as error:
            errors.append(error)
        finally:
            connections.close_all()

    threads = [threading.Thread(target=run, args=(i,)) for i in range(count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    if errors:
        raise errors[0]
    return [r for r in results if r is not None]
