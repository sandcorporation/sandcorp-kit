"""상태 백엔드 계약 시험의 공용 도우미 — 같은 묶음을 백엔드마다 매개변수로 돌린다.

백엔드가 쓸 수 없는 환경(SQLite 의 db 동시성, Redis 서버 없음)은 `skip_reason` 이 이유를 준다.
"""

from __future__ import annotations

import os
import threading
import time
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


def wait_for(condition: Callable[[], bool], *, timeout: float = 5.0) -> bool:
    """`condition` 이 참이 될 때까지 짧게 되묻는다(사건 기다리기). 시한이 지나면 False."""
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.005)
    return True


def lock_waiters() -> int:
    """지금 DB 에서 행 잠금을 기다리는 세션 수(PostgreSQL·MySQL). SQLite 는 0."""
    sql = {
        # `pg_stat_activity` 는 트랜잭션 안에서 처음 읽은 모습으로 굳는다(`stats_fetch_consistency`)
        "postgresql": "SELECT count(*) FROM (SELECT pg_stat_clear_snapshot()) AS fresh,"
        " pg_stat_activity WHERE wait_event_type = 'Lock'",
        "mysql": "SELECT count(*) FROM performance_schema.data_lock_waits",
    }.get(connection.vendor)
    if sql is None:
        return 0
    with connection.cursor() as cursor:
        cursor.execute(sql)
        return int(cursor.fetchone()[0])
