"""transactional 시험의 teardown: 쓴 표만 비운다(conftest `fast_flush`, #192).

새 방식과 전체 flush 의 뒤 상태(표별 행 수)가 같은지, 추적이 놓치거나 해석 못 하는 경우에는 전체
flush 로 돌아가는지 본다. conftest 를 따로 한 벌 불러 와 기다림·추적의 상태를 이 시험 몫으로 쓴다
(세션에 걸린 진짜 추적은 이 시험이 쓴 것을 끝에서 그대로 치운다).
"""

import importlib.util
import sys
import threading
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db import connection
from django.db.backends.signals import connection_created

from sandcorp_kit.core.models import Tenant

ROOT = Path(__file__).resolve().parents[2]
pytestmark = pytest.mark.django_db(transaction=True)


def _conftest() -> ModuleType:
    spec = importlib.util.spec_from_file_location("conftest_flush_copy", ROOT / "conftest.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        del sys.modules[spec.name]
    return module


def _write_some_rows() -> None:
    tenant = Tenant.objects.create(slug="flush-a", name="비움 시험")
    get_user_model().objects.create(username="flush-user")
    Tenant.objects.create(slug="flush-b", name=tenant.name)


def _tracked(kit: ModuleType) -> Any:
    kit._flush.tables = kit._flush.baseline = None
    kit._flush_start(connection)
    tracker = kit._WriteTracker()
    connection.execute_wrappers.append(tracker)
    return tracker


def test_fast_flush_leaves_the_state_a_full_flush_leaves() -> None:
    kit = _conftest()
    tracker = _tracked(kit)
    before = dict(kit._flush.baseline)

    _write_some_rows()
    assert kit._counts(connection, kit._flush.tables) != before
    connection.execute_wrappers.remove(tracker)
    assert tracker.exact and {"kit_core_tenant", "auth_user"} <= tracker.tables
    assert kit.fast_flush(connection, tracker) is True
    fast = kit._counts(connection, kit._flush.tables)

    # 같은 쓰기를 전체 flush 로 비운 뒤와 표별 행 수를 견준다. 시험 본문 안에서는 post_migrate 를
    # 돌리지 않는다(`_isolated_ext` 가 건 등록부로 전역 역할을 다시 동기화하면 달라진다 — 시험 끝의
    # 진짜 teardown 이 제 자리에서 돈다). flush 는 시작 때 행이 있던 표까지 비우므로, 쓴 표는 둘 다
    # 0 이고 새 방식은 거기에 시작 상태(행이 있던 표)를 그대로 둔다.
    _write_some_rows()
    call_command(
        "flush", verbosity=0, interactive=False, database="default", inhibit_post_migrate=True
    )
    full = kit._counts(connection, kit._flush.tables)

    assert fast == before and full == {}
    assert {"kit_core_tenant", "auth_user"}.isdisjoint(fast)


@pytest.mark.parametrize(
    "statement",
    [
        'TRUNCATE "kit_core_tenant"',
        'COPY "kit_core_tenant" FROM STDIN',
        'WITH moved AS (DELETE FROM "kit_core_tenant" RETURNING *) SELECT 1',
    ],
)
def test_statements_the_tracker_cannot_read_send_it_to_a_full_flush(statement: str) -> None:
    kit = _conftest()
    tracker = kit._WriteTracker()

    tracker(lambda *args: None, statement, (), False, {})

    assert tracker.exact is False
    assert kit.fast_flush(connection, tracker) is False


def test_tracker_reads_writes_and_ignores_reads() -> None:
    kit = _conftest()
    tracker = kit._WriteTracker()
    for sql in (
        'INSERT INTO "kit_core_tenant" ("id") VALUES (%s)',
        'UPDATE "kit_audit_chain_head" SET "last_seq" = 1',
        'DELETE FROM "kit_core_membership" WHERE x = 1',
        "SELECT 1",
        "SAVEPOINT s1",
        "RELEASE SAVEPOINT s1",
        "SET CONSTRAINTS ALL IMMEDIATE",
        "(SELECT 1) UNION (SELECT 2)",
    ):
        tracker(lambda *args: None, sql, (), False, {})

    assert tracker.exact
    assert tracker.tables == {"kit_core_tenant", "kit_audit_chain_head", "kit_core_membership"}


def test_writing_a_table_that_had_rows_at_the_start_goes_to_a_full_flush() -> None:
    kit = _conftest()
    tracker = _tracked(kit)
    started_with = next(iter(kit._flush.baseline))  # 행이 있던 표(ContentType 등)
    tracker(lambda *args: None, f'UPDATE "{started_with}" SET x = 1', (), False, {})

    assert tracker.tables == {started_with}
    assert kit.fast_flush(connection, tracker) is False
    connection.execute_wrappers.remove(tracker)


def test_a_write_the_tracker_missed_is_found_by_the_check() -> None:
    kit = _conftest()
    tracker = _tracked(kit)
    connection.execute_wrappers.remove(tracker)  # 추적을 떼고 쓴다(COPY·원시 연결의 쓰기 같은 것)
    Tenant.objects.create(slug="missed", name="놓친 쓰기")

    assert tracker.tables == set()
    assert kit.fast_flush(connection, tracker) is False  # 확인 질의가 남은 행을 찾는다
    assert Tenant.objects.filter(slug="missed").exists()  # 이 시험 끝의 진짜 teardown 이 치운다


def test_writes_from_another_thread_connection_are_tracked() -> None:
    kit = _conftest()
    tracker = _tracked(kit)
    kit.__dict__["_live_tracker"] = tracker
    connection_created.connect(kit._attach_tracker, dispatch_uid="kit-fast-flush-copy")

    def write() -> None:
        from django.db import connection as own

        Tenant.objects.create(slug="from-thread", name="스레드")
        own.close()

    try:
        worker = threading.Thread(target=write)
        worker.start()
        worker.join()
    finally:
        connection_created.disconnect(dispatch_uid="kit-fast-flush-copy")
        connection.execute_wrappers.remove(tracker)
    assert tracker.tables == {"kit_core_tenant"}
    assert kit.fast_flush(connection, tracker) is True
    assert not Tenant.objects.filter(slug="from-thread").exists()


def _run(sql: str) -> None:
    with connection.cursor() as cursor:
        cursor.execute(sql)


def _q(name: str) -> str:
    return connection.ops.quote_name(name)


@pytest.mark.skipif(
    connection.vendor not in ("postgresql", "mysql"), reason="빠른 비우기는 PG·MySQL"
)
def test_ddl_that_leaves_the_shape_as_found_still_gets_the_fast_flush() -> None:
    kit = _conftest()
    tracker = _tracked(kit)
    _run(f"CREATE TABLE {_q('kit_scratch')} (id int)")
    _run(f"ALTER TABLE {_q('kit_core_tenant')} ADD COLUMN scratch int")
    _run(f"ALTER TABLE {_q('kit_core_tenant')} DROP COLUMN scratch")
    _run(f"DROP TABLE {_q('kit_scratch')}")
    Tenant.objects.create(slug="ddl-a", name="돌려놓은 DDL")
    connection.execute_wrappers.remove(tracker)

    assert tracker.exact and tracker.ddl
    assert kit.fast_flush(connection, tracker) is True
    assert not Tenant.objects.filter(slug="ddl-a").exists()


@pytest.mark.skipif(
    connection.vendor not in ("postgresql", "mysql"), reason="빠른 비우기는 PG·MySQL"
)
@pytest.mark.parametrize("change", ["table", "column"])
def test_ddl_that_changes_the_shape_goes_to_a_full_flush(change: str) -> None:
    kit = _conftest()
    tracker = _tracked(kit)
    if change == "table":
        do, undo = f"CREATE TABLE {_q('kit_scratch')} (id int)", f"DROP TABLE {_q('kit_scratch')}"
    else:
        tenant = _q("kit_core_tenant")
        do, undo = (
            f"ALTER TABLE {tenant} ADD COLUMN scratch int",
            f"ALTER TABLE {tenant} DROP COLUMN scratch",
        )
    _run(do)
    connection.execute_wrappers.remove(tracker)
    try:
        assert kit.fast_flush(connection, tracker) is False
    finally:
        _run(undo)


@pytest.mark.skipif(
    connection.vendor not in ("postgresql", "mysql"), reason="빠른 비우기는 PG·MySQL"
)
def test_a_migration_record_left_changed_goes_to_a_full_flush() -> None:
    kit = _conftest()
    tracker = _tracked(kit)
    tracker(lambda *args: None, "DELETE FROM django_migrations WHERE 1 = 0", (), False, {})
    assert tracker.migrations and tracker.tables == set()
    connection.execute_wrappers.remove(tracker)
    assert kit.fast_flush(connection, tracker) is True  # 행 수 그대로 — 쓴 것으로 치지 않는다

    kit._flush.applied = (kit._flush.applied or 0) + 1  # 시작보다 적게 남은 것처럼
    assert kit.fast_flush(connection, tracker) is False
