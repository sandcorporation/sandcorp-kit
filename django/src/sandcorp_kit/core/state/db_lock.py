"""db 백엔드의 이름 붙은 잠금 — 행이 없는 잠금(`kit_auth` 가 없어도 쓴다).

행이 있는 잠금은 그 행을 `select_for_update` 로 직접 잠그는 것이다(DB 행의 정합성을 지키므로 키트의
grant 판·토큰 행 잠금이 그렇다). 이 포트는 잠글 행이 없을 때를 맡는다.
"""

from __future__ import annotations

import hashlib
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from django.db import DEFAULT_DB_ALIAS, connections
from django.db.backends.base.base import BaseDatabaseWrapper

from sandcorp_kit.core import ids
from sandcorp_kit.core.state.memory import MemoryLock
from sandcorp_kit.core.state.ports import LockHandle, acquire_within


@dataclass(slots=True)
class _Session:
    name: str
    connection: BaseDatabaseWrapper
    vendor: str
    key: str | int
    timer: threading.Timer


def _advisory_key(vendor: str, name: str) -> str | int:
    digest = hashlib.sha256(f"sandcorp-kit:lock:{name}".encode()).digest()
    if vendor == "postgresql":
        return int.from_bytes(digest[:8], "big") >> 1  # bigint(부호 있음) 안
    return "kit:" + digest.hex()[:48]  # MySQL 잠금 이름은 64자까지


def _sql(vendor: str, verb: str) -> str:
    if vendor == "postgresql":
        return {
            "lock": "SELECT pg_try_advisory_lock(%s)",
            "unlock": "SELECT pg_advisory_unlock(%s)",
        }[verb]
    return {"lock": "SELECT GET_LOCK(%s, 0)", "unlock": "SELECT RELEASE_LOCK(%s)"}[verb]


def _call(connection: BaseDatabaseWrapper, sql: str, key: str | int) -> bool:
    """잠금 함수 한 번 — 결과(잡았나·풀었나)의 참 거짓."""
    cursor = connection.cursor()  # check_tenancy: allow — 잠금 함수만 부른다, 표를 읽지 않는다
    try:
        cursor.execute(sql, [key])
        row = cursor.fetchone()
    finally:
        cursor.close()
    return row is not None and bool(row[0])


class DbLock:
    """db 백엔드의 이름 붙은 잠금 — 행이 없는 잠금이다(행이 있으면 `lock_row`).

    PostgreSQL `pg_try_advisory_lock`·MySQL `GET_LOCK` 을 잠금마다 따로 연 연결 하나에 건다. 연결이
    잠금의 수명이라 프로세스가 죽으면 서버가 풀고, `ttl` 이 지나면 타이머가 연결을 닫아 푼다.
    이 둘이 없는 DB(SQLite)에서는 프로세스 잠금으로 대신한다(서버 DB 가 아니라 프로세스가 하나다).
    """

    def __init__(self, alias: str = DEFAULT_DB_ALIAS) -> None:
        self._alias = alias
        self._guard = threading.Lock()
        self._open: dict[str, _Session] = {}
        self._fallback = MemoryLock()

    def acquire(self, name: str, *, ttl: float) -> LockHandle | None:
        vendor = connections[self._alias].vendor
        if vendor not in ("postgresql", "mysql"):
            return self._fallback.acquire(name, ttl=ttl)
        key = _advisory_key(vendor, name)
        connection = connections.create_connection(self._alias)
        connection.inc_thread_sharing()  # 타이머 스레드가 닫는다
        try:
            got = _call(connection, _sql(vendor, "lock"), key)
        except BaseException:
            connection.close()
            raise
        if not got:
            connection.close()
            return None
        token = ids.token_urlsafe(16)
        timer = threading.Timer(ttl, self._expire, args=(token,))
        timer.daemon = True
        with self._guard:
            self._open[token] = _Session(name, connection, vendor, key, timer)
        timer.start()
        return LockHandle(name, token)

    def release(self, handle: LockHandle) -> bool:
        with self._guard:
            session = self._open.get(handle.token)
            if session is not None and session.name == handle.name:
                del self._open[handle.token]
            else:
                session = None
        if session is None:
            return self._fallback.release(handle)
        session.timer.cancel()
        self._close(session)
        return True

    def _expire(self, token: str) -> None:
        with self._guard:
            session = self._open.pop(token, None)
        if session is not None:
            self._close(session)

    @staticmethod
    def _close(session: _Session) -> None:
        try:
            _call(session.connection, _sql(session.vendor, "unlock"), session.key)
        finally:
            session.connection.close()  # 연결이 닫히면 서버도 잠금을 푼다

    @contextmanager
    def held(self, name: str, *, ttl: float, wait: float = 0.0) -> Iterator[LockHandle | None]:
        handle = acquire_within(self, name, ttl=ttl, wait=wait)
        try:
            yield handle
        finally:
            if handle is not None:
                self.release(handle)
