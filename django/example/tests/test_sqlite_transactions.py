"""데모의 파일 SQLite 는 동시 「읽은 뒤 쓰기」에서 `database is locked` 를 내지 않는다.

DEFERRED 트랜잭션은 읽기 잠금을 쥔 둘이 함께 쓰기로 올리면 한쪽이 SQLITE_BUSY 를 기다림 없이
받는다(감사 사슬 머리 `_lock_head` 의 꼴 — `/kit/ai/rules` 거부 감사 두 건이 500). 데모 설정은
IMMEDIATE 로 열어 뒤 요청이 기다리게 한다.
"""

import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from config.settings import _database
from django.db import OperationalError
from django.db.utils import ConnectionHandler


@pytest.fixture
def file_sqlite(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, django_db_blocker: Any
) -> Iterator[ConnectionHandler]:
    monkeypatch.setenv("DB_ENGINE", "sqlite")
    handler = ConnectionHandler({"default": {**_database(), "NAME": str(tmp_path / "demo.db")}})
    with django_db_blocker.unblock():
        with handler["default"].cursor() as cursor:
            cursor.execute("CREATE TABLE head (k TEXT PRIMARY KEY, n INTEGER)")
            cursor.execute("INSERT INTO head VALUES ('chain', 0)")
        yield handler
        handler.close_all()


def _bump(handler: ConnectionHandler, after_read: threading.Event | None = None) -> None:
    """트랜잭션 하나: 머리를 읽고(`after_read` 를 알리고) 하나 올린다 — 사슬 머리 꼴."""
    conn = handler["default"]
    conn.set_autocommit(False, force_begin_transaction_with_broken_autocommit=True)
    try:
        with conn.cursor() as cursor:
            cursor.execute("SELECT n FROM head WHERE k = 'chain'")
            (n,) = cursor.fetchone()
            if after_read is not None:
                after_read.set()
            cursor.execute("UPDATE head SET n = %s WHERE k = 'chain'", [n + 1])
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.set_autocommit(True)


def test_demo_sqlite_opens_immediate_transactions(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DB_ENGINE", "sqlite")
    options = _database()["OPTIONS"]
    assert isinstance(options, dict)
    assert options["transaction_mode"] == "IMMEDIATE" and options["timeout"] >= 5


def test_concurrent_read_then_write_waits_instead_of_database_locked(
    file_sqlite: ConnectionHandler,
) -> None:
    errors: list[BaseException] = []
    b_read = threading.Event()

    def other_request() -> None:
        try:
            _bump(file_sqlite, b_read)
        except OperationalError as error:
            errors.append(error)
        finally:
            file_sqlite["default"].close()

    # A 가 읽은 뒤 B 를 띄운다. DEFERRED 면 B 도 읽고(사건) 둘이 함께 쓰기로 올라 한쪽이 BUSY.
    # IMMEDIATE 면 B 는 A 가 커밋할 때까지 BEGIN 에서 기다려 사건이 오지 않는다.
    conn = file_sqlite["default"]
    conn.set_autocommit(False, force_begin_transaction_with_broken_autocommit=True)
    with conn.cursor() as cursor:
        cursor.execute("SELECT n FROM head WHERE k = 'chain'")
        (n,) = cursor.fetchone()
        worker = threading.Thread(target=other_request)
        worker.start()
        b_read.wait(timeout=0.5)
        try:
            cursor.execute("UPDATE head SET n = %s WHERE k = 'chain'", [n + 1])
            conn.commit()
        except OperationalError as error:
            errors.append(error)
            conn.rollback()
    conn.set_autocommit(True)
    worker.join(timeout=8)

    assert not worker.is_alive()
    assert [str(e) for e in errors] == []
    with conn.cursor() as cursor:
        cursor.execute("SELECT n FROM head")
        assert cursor.fetchone() == (2,)
