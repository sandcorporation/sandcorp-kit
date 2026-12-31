"""transactional 시험의 teardown: 쓴 표만 비운다(`sandcorp_kit.core.db_testing`, #192·#397).

새 방식과 전체 flush 의 뒤 상태(표별 행 수)가 같은지, 추적이 놓치거나 해석 못 하는 경우에는 전체
flush 로 돌아가는지 본다. 플러그인 모듈을 따로 한 벌 불러 와 추적의 상태를 이 시험 몫으로 쓴다
(세션에 걸린 진짜 추적은 이 시험이 쓴 것을 끝에서 그대로 치운다).
"""

import importlib.util
import os
import sys
import threading
from collections.abc import Callable, Generator
from http.client import HTTPConnection
from types import ModuleType
from typing import Any
from urllib.parse import urlsplit

import pytest
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db import connection, connections, transaction
from django.db.backends.signals import connection_created
from django.http import HttpRequest, HttpResponse
from django.test import override_settings
from django.urls import path
from pytest_django import DjangoDbBlocker
from pytest_django.live_server_helper import LiveServer

from sandcorp_kit.core.db_testing import assert_fast_teardown
from sandcorp_kit.core.models import Membership, Tenant
from sandcorp_kit.perm.models import Role, RoleAssignment
from tests.state_backends import wait_blocked

pytestmark = pytest.mark.django_db(transaction=True)
needs_fast_teardown = pytest.mark.skipif(
    connection.vendor not in ("postgresql", "mysql")
    or os.environ.get("KIT_TEST_FULL_FLUSH") == "1",
    reason="빠른 비우기는 PG·MySQL, KIT_TEST_FULL_FLUSH=1 이면 꺼져 있다",
)


def _plugin() -> ModuleType:
    spec = importlib.util.find_spec("sandcorp_kit.core.db_testing")
    assert spec is not None and spec.origin is not None and spec.loader is not None
    spec = importlib.util.spec_from_file_location("db_testing_flush_copy", spec.origin)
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
    kit = _plugin()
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
    kit = _plugin()
    tracker = kit._WriteTracker()

    tracker(lambda *args: None, statement, (), False, {})

    assert tracker.exact is False
    assert kit.fast_flush(connection, tracker) is False


def test_tracker_reads_writes_and_ignores_reads() -> None:
    kit = _plugin()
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
    kit = _plugin()
    tracker = _tracked(kit)
    started_with = next(iter(kit._flush.baseline))  # 행이 있던 표(ContentType 등)
    tracker(lambda *args: None, f'UPDATE "{started_with}" SET x = 1', (), False, {})

    assert tracker.tables == {started_with}
    assert kit.fast_flush(connection, tracker) is False
    connection.execute_wrappers.remove(tracker)


def test_a_write_the_tracker_missed_is_found_by_the_check() -> None:
    kit = _plugin()
    tracker = _tracked(kit)
    connection.execute_wrappers.remove(tracker)  # 추적을 떼고 쓴다(COPY·원시 연결의 쓰기 같은 것)
    Tenant.objects.create(slug="missed", name="놓친 쓰기")

    assert tracker.tables == set()
    assert kit.fast_flush(connection, tracker) is False  # 확인 질의가 남은 행을 찾는다
    assert Tenant.objects.filter(slug="missed").exists()  # 이 시험 끝의 진짜 teardown 이 치운다


def test_writes_from_another_thread_connection_are_tracked() -> None:
    kit = _plugin()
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
    kit = _plugin()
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
    kit = _plugin()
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
    kit = _plugin()
    tracker = _tracked(kit)
    tracker(lambda *args: None, "DELETE FROM django_migrations WHERE 1 = 0", (), False, {})
    assert tracker.migrations and tracker.tables == set()
    connection.execute_wrappers.remove(tracker)
    assert kit.fast_flush(connection, tracker) is True  # 행 수 그대로 — 쓴 것으로 치지 않는다

    kit._flush.applied = (kit._flush.applied or 0) + 1  # 시작보다 적게 남은 것처럼
    assert kit.fast_flush(connection, tracker) is False


# ── 앱의 확인 도구 `assert_fast_teardown` ──────────────────────────────────────────────────


def _global_role() -> Role:
    """처음부터 있던 행(post_migrate 가 만든 전역 역할)."""
    return Role.objects.get(tenant=None, key="admin")


@needs_fast_teardown
def test_assert_fast_teardown_passes_writes_around_rows_that_were_there_from_the_start() -> None:
    role = _global_role()
    with assert_fast_teardown():
        # 전역 역할 표가 가리키는 표(테넌트)와 그 표를 가리키는 표(역할 부여)에 쓴다
        tenant = Tenant.objects.create(slug="probe", name="확인")
        user = get_user_model().objects.create(username="probe")
        member = Membership.objects.create(tenant=tenant, user=user)
        RoleAssignment.objects.create(membership=member, role=role)
    assert not Tenant.objects.exists()
    assert _global_role().pk == role.pk


@needs_fast_teardown
@pytest.mark.parametrize(
    ("statement", "reason"),
    [
        (
            "UPDATE kit_perm_role SET name = name",
            "처음부터 행이 있던 표를 썼다: kit_perm_role",
        ),
        ("WITH one AS (SELECT 1 AS n) SELECT n FROM one", "해석하지 못한 문장: WITH one"),
    ],
)
def test_assert_fast_teardown_names_the_table_or_statement_in_the_way(
    statement: str, reason: str
) -> None:
    with pytest.raises(AssertionError, match=reason), assert_fast_teardown():
        _run(statement)


@needs_fast_teardown
def test_assert_fast_teardown_compares_row_contents_not_just_counts() -> None:
    role = _global_role()

    def unseen_rename(name: str) -> None:  # 추적을 거치지 않는 드라이버 연결의 쓰기
        connection.ensure_connection()
        with connection.connection.cursor() as cursor:
            cursor.execute("UPDATE kit_perm_role SET name = %s WHERE id = %s", [name, role.pk])

    with (
        pytest.raises(AssertionError, match="쓰기 전과 다르다 — kit_perm_role"),
        assert_fast_teardown(),
    ):
        unseen_rename("몰래 바꿈")
    # 끝의 teardown 은 전체 flush 다 — 바뀐 이름은 다음 시험에 남지 않는다


@needs_fast_teardown
def test_assert_fast_teardown_refuses_to_start_after_a_write() -> None:
    Tenant.objects.create(slug="early", name="먼저 씀")

    with (
        pytest.raises(AssertionError, match=r"첫 쓰기 앞에서.*kit_core_tenant"),
        assert_fast_teardown(),
    ):
        pass


# ── `live_server` ───────────────────────────────────────────────────────────────────────


@needs_fast_teardown
def test_cleanup_waits_for_a_write_another_connection_has_not_committed_yet() -> None:
    written, commit, cleaned = threading.Event(), threading.Event(), threading.Event()
    blocked: list[bool] = []

    def unfinished_request() -> None:
        with transaction.atomic():
            Tenant.objects.create(slug="uncommitted", name="끝나지 않은 요청")
            written.set()
            commit.wait(8)
            # 정리가 기다리는 동안 더 쓴 표
            get_user_model().objects.create(username="uncommitted")
        connection.close()

    def release() -> None:
        blocked.append(wait_blocked(cleaned.is_set, timeout=5))
        commit.set()

    request, releaser = (
        threading.Thread(target=unfinished_request),
        threading.Thread(target=release),
    )
    try:
        with assert_fast_teardown():
            request.start()
            assert written.wait(5)
            releaser.start()
        cleaned.set()
    finally:
        cleaned.set()
        releaser.join()
        commit.set()
        request.join()

    assert blocked == [True]
    assert not Tenant.objects.filter(slug="uncommitted").exists()
    assert not get_user_model().objects.filter(username="uncommitted").exists()


def _kept_view(request: HttpRequest, act: str) -> HttpResponse:
    if act == "rename":
        Role.objects.filter(tenant=None, key="admin").update(name="서버가 바꿈")
    elif act == "close":
        connection.close()
        return HttpResponse()
    else:
        Tenant.objects.exists()
    return HttpResponse(str(id(connection.connection)))


class _KeptUrls:
    urlpatterns = (path("<str:act>/", _kept_view),)


@pytest.fixture(scope="module")
def kept_server(
    django_db_setup: None, django_db_blocker: DjangoDbBlocker, live_server: LiveServer
) -> Generator[Callable[[str], str]]:
    """`live_server` 스레드의 지속 연결 하나(keep-alive + `CONN_MAX_AGE=None`). 모듈 범위라 시험의
    추적이 시작되기 전에 연결이 열린다 — 앞 시험에서 열린 채 남은 연결과 같다."""
    client = HTTPConnection(urlsplit(live_server.url).netloc, timeout=5)

    def ask(act: str) -> str:
        client.request("GET", f"/{act}/")
        response = client.getresponse()
        body = response.read().decode()
        assert response.status == 200, body
        return body

    with pytest.MonkeyPatch.context() as patch, override_settings(ROOT_URLCONF=_KeptUrls):
        patch.setitem(connections.settings["default"], "CONN_MAX_AGE", None)
        try:
            with django_db_blocker.unblock():
                ask("read")
            yield ask
            with django_db_blocker.unblock():
                ask("close")  # 시험 DB 를 지우기 전에 서버 스레드의 연결을 닫는다
        finally:
            client.close()


@needs_fast_teardown
def test_a_server_connection_left_open_from_before_the_test_is_tracked(
    kept_server: Callable[[str], str],
) -> None:
    opened = kept_server("read")

    with (
        pytest.raises(AssertionError, match="처음부터 행이 있던 표를 썼다: kit_perm_role"),
        assert_fast_teardown(),
    ):
        assert kept_server("rename") == opened  # 같은 DB 연결을 다시 쓴다
