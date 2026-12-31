"""transactional 시험의 teardown: 쓴 표만 비운다(spec/testing.md) — 운영 코드는 import 하지 않는다.

PYTEST_DONT_REWRITE

앱의 루트 `conftest.py` 에 한 줄이면 켜진다(pytest·pytest-django 필요)::

    pytest_plugins = ["sandcorp_kit.core.db_testing"]

`transaction=True`·`live_server` 시험은 끝에 전 테이블 TRUNCATE 와 post_migrate(ContentType·권한
다시 만들기)를 돈다 — 시험당 약 70ms. 시험 중 모든 연결의 `execute_wrapper` 로 쓴 표
(INSERT·UPDATE·DELETE)를 모아 끝에서 그 표만 DELETE 하고, 아래 어느 하나면 전체 flush 로 돌아간다
(상태는 늘 같다):

- 해석 못 한 문장·COPY·여러 DB·`reset_sequences`·`serialized_rollback`·`available_apps`
  ·PostgreSQL/MySQL 밖
- DDL(CREATE·ALTER·DROP)을 돌렸는데 끝난 뒤 표·칸 모양이 시작 때와 다르다(마이그레이션 되돌림
  시험이 제 자리로 돌려놓았으면 쓴 표만 비운다. `django_migrations` 에 쓴 것은 행 수를 대조한다)
- 시작 때 이미 행이 있던 표(ContentType·권한·전역 역할)를 시험이 썼다
- 비운 뒤 확인(표마다 EXISTS·시작 때 행 수 대조 질의 하나)이 어긋났다 — 추적이 놓친 쓰기

`KIT_TEST_FULL_FLUSH=1` 이면 끈다(비교·진단용). 앱의 시험은 `assert_fast_teardown` 으로 자기 쓰기가
빠른 길로 끝나는지 확인한다.
"""

from __future__ import annotations

import os
import re
from collections import Counter
from collections.abc import Callable, Generator, Iterable, Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any

import pytest

if TYPE_CHECKING:
    from django.db.backends.base.base import BaseDatabaseWrapper
    from django.db.backends.utils import CursorWrapper
    from django.test import TransactionTestCase

__all__ = ["assert_fast_teardown", "flush_stats"]

_OFF = "KIT_TEST_FULL_FLUSH"
_VENDORS = ("postgresql", "mysql")
_FLUSH_READ = re.compile(
    r"^\s*\(*\s*(?:SELECT|SAVEPOINT|RELEASE|ROLLBACK|BEGIN|COMMIT|START|SET|SHOW|LOCK|EXPLAIN)\b",
    re.I,
)
_FLUSH_WRITE = re.compile(
    r"^\s*(?:INSERT\s+INTO|UPDATE|DELETE\s+FROM|REPLACE\s+INTO)\s+(?:ONLY\s+)?[`\"]?(\w+)[`\"]?(?=[\s(]|$)",
    re.I,
)
_FLUSH_DDL = re.compile(r"^\s*(?:CREATE|ALTER|DROP)\b", re.I)
flush_stats = {"fast": 0, "full": 0, "fallback": 0}

# django-stubs 의 `execute_wrapper` 서명 그대로(`Any` 자리는 드라이버에 넘기는 값이다)
_Execute = Callable[[str, Any, bool, dict[str, Any]], Any]


class _WriteTracker:
    """연결 `execute_wrapper` — 쓴 표를 모은다. 해석 못 한 문장이 있으면 `exact` 가 거짓이다."""

    def __init__(self, case: type[TransactionTestCase] | None = None) -> None:
        self.case = case  # 이 추적을 연 시험 — 플러그인이 건 것만 있다
        self.tables: set[str] = set()
        self.unread: str | None = None  # 해석 못 한 첫 문장
        self.migrations = False  # 마이그레이션 적용 기록(`django_migrations`)을 썼다
        self.ddl = False  # DDL 을 돌렸다 — 끝난 뒤 표·칸 모양이 시작과 같아야 쓴 표만 비운다

    @property
    def exact(self) -> bool:
        return self.unread is None

    def __call__(
        self, execute: _Execute, sql: str, params: Any, many: bool, context: dict[str, Any]
    ) -> Any:
        text = sql if isinstance(sql, str) else str(sql)
        found = _FLUSH_WRITE.match(text)
        if found:
            if found.group(1) == "django_migrations":
                self.migrations = True  # 모델 표가 아니다 — 끝에서 행 수만 대조
            else:
                self.tables.add(found.group(1))
        elif _FLUSH_DDL.match(text):
            self.ddl = True
        elif not _FLUSH_READ.match(text) and self.unread is None:
            self.unread = text[:300]
        return execute(sql, params, many, context)


class _FlushState:
    tables: list[str] | None = None  # 모델 표 이름(전체 flush 뒤에는 다시 잰다)
    baseline: dict[str, int] | None = None  # 시험 시작 때 행이 있던 표 → 행 수
    schema: frozenset[tuple[object, ...]] | None = None  # 시작 때 (표, 칸, 형, NULL 허용) 모음
    applied: int | None = None  # 시작 때 적용된 마이그레이션 수


_flush = _FlushState()
_live_tracker: _WriteTracker | None = None  # 지금 transactional 시험의 추적


def _track(execute: _Execute, sql: str, params: Any, many: bool, context: dict[str, Any]) -> Any:
    """연결에 걸리는 것은 이 함수 하나다 — 부를 때의 추적으로 넘긴다. 앞 시험에서 열린 채 남은
    연결(`live_server` 스레드의 지속 연결)의 쓰기도 지금 시험이 센다."""
    tracker = _live_tracker
    if tracker is None:
        return execute(sql, params, many, context)
    return tracker(execute, sql, params, many, context)


def _attach_tracker(sender: object, connection: BaseDatabaseWrapper, **kwargs: object) -> None:
    """연결에 한 번만 건다. 맨 앞에 넣는다 — `connection.execute_wrapper()` 블록 안에서 연결이
    열려도 블록이 끝에서 빼는 것(맨 뒤)이 이것이 아니게."""
    if _track not in connection.execute_wrappers:
        connection.execute_wrappers.insert(0, _track)


def _counts(connection: BaseDatabaseWrapper, names: list[str]) -> dict[str, int]:
    """행이 있는 표와 행 수."""
    quote = connection.ops.quote_name
    sql = " UNION ALL ".join(f"SELECT '{t}', COUNT(*) FROM {quote(t)}" for t in names)
    with connection.cursor() as cursor:  # check_tenancy: allow — 시험 뒤처리는 표 전체를 본다
        cursor.execute(sql)
        return {name: int(count) for name, count in cursor.fetchall() if count}


def _mismatches(
    connection: BaseDatabaseWrapper, names: list[str], baseline: dict[str, int]
) -> list[str]:
    """시작 때와 다른 표 — 시작 때 비었던 표는 행이 있으면, 행이 있던 표는 행 수가 다르면."""
    quote = connection.ops.quote_name
    dual = " FROM DUAL" if connection.vendor == "mysql" else ""
    parts = []
    for t in names:
        if t in baseline:
            cond = f"(SELECT COUNT(*) FROM {quote(t)}) <> {baseline[t]}"
        else:
            cond = f"EXISTS (SELECT 1 FROM {quote(t)})"
        parts.append(f"SELECT '{t}'{dual} WHERE {cond}")
    with connection.cursor() as cursor:  # check_tenancy: allow — 시험 뒤처리는 표 전체를 본다
        cursor.execute(" UNION ALL ".join(parts))
        return [row[0] for row in cursor.fetchall()]


def _schema(connection: BaseDatabaseWrapper) -> frozenset[tuple[object, ...]]:
    """지금 DB 의 표·칸 모양 — DDL 시험이 제 자리로 돌려놓았는지 대조한다."""
    where = "DATABASE()" if connection.vendor == "mysql" else "current_schema()"
    with connection.cursor() as cursor:  # check_tenancy: allow — 시험 뒤처리의 카탈로그 읽기
        cursor.execute(
            "SELECT table_name, column_name, data_type, is_nullable "
            f"FROM information_schema.columns WHERE table_schema = {where}"
        )
        return frozenset(tuple(row) for row in cursor.fetchall())


def _applied_count(connection: BaseDatabaseWrapper) -> int:
    with connection.cursor() as cursor:  # check_tenancy: allow — 시험 뒤처리의 카탈로그 읽기
        cursor.execute("SELECT COUNT(*) FROM django_migrations")
        return int(cursor.fetchone()[0])


def _flush_start(connection: BaseDatabaseWrapper) -> None:
    """시험 시작: 표 목록·시작 상태(행이 있던 표와 행 수)를 알아 둔다."""
    if _flush.tables is None:
        _flush.tables = sorted(
            connection.introspection.django_table_names(only_existing=True, include_views=False)
        )
        _flush.baseline = None
    if _flush.baseline is None:
        _flush.baseline = _counts(connection, _flush.tables)
        _flush.schema = _schema(connection)
        _flush.applied = _applied_count(connection)


def _listed(tables: Iterable[object]) -> str:
    return ", ".join(sorted(str(table) for table in tables))


def _blocker(connection: BaseDatabaseWrapper, tracker: _WriteTracker) -> str | None:
    """쓴 표만 비워서는 안 되는 까닭. 없으면 None."""
    names, baseline = _flush.tables, _flush.baseline
    if names is None or baseline is None:
        return "시작 상태를 재지 못했다"
    if tracker.unread is not None:
        return f"해석하지 못한 문장: {tracker.unread}"
    if connection.vendor not in _VENDORS:
        return f"{connection.vendor} 는 PostgreSQL·MySQL 이 아니다"
    written = set(tracker.tables)  # 다른 스레드가 더 넣을 수 있어 사본으로 본다
    if not tracker.ddl and (unknown := written - set(names)):
        return f"모델 표가 아닌 표에 썼다: {_listed(unknown)}"
    if seeded := written & set(baseline):
        return f"처음부터 행이 있던 표를 썼다: {_listed(seeded)}"
    if tracker.ddl and (now := _schema(connection)) != _flush.schema:
        changed = {row[0] for row in now ^ (_flush.schema or frozenset())}
        return f"DDL 뒤 표·칸 모양이 시작과 다르다: {_listed(changed)}"
    if tracker.migrations and _applied_count(connection) != _flush.applied:
        return "django_migrations 의 행 수가 시작과 다르다"
    return None


def _empty_written(
    connection: BaseDatabaseWrapper,
    cursor: CursorWrapper,
    tracker: _WriteTracker,
    names: set[str],
) -> str | None:
    """쓴 표를 비운다(부른 쪽의 트랜잭션 안). 비워서는 안 되면 까닭.

    아직 커밋되지 않은 쓰기(`live_server` 의 끝나지 않은 요청)를 TRUNCATE 처럼 기다린다 — 안 그러면
    그 행이 다음 시험에 남는다. PostgreSQL 의 DELETE 는 그 행을 못 보고 지나가므로 먼저 표를 잠그고,
    MySQL 의 DELETE 는 스스로 기다린다. 기다리는 동안 그 요청이 더 쓴 표도 같이 비운다."""
    quote = connection.ops.quote_name
    postgres = connection.vendor == "postgresql"
    done: set[str] = set()
    while more := (set(tracker.tables) & names) - done:
        if postgres:
            cursor.execute(f"LOCK TABLE {', '.join(map(quote, sorted(more)))} IN EXCLUSIVE MODE")
        else:
            for table in sorted(more):
                cursor.execute(f"DELETE FROM {quote(table)}")
        done |= more
    # 기다리는 동안 들어온 쓰기까지 넣고 다시 판정한다
    if reason := _blocker(connection, tracker):
        return reason
    if postgres:
        for table in sorted(done):
            cursor.execute(f"DELETE FROM {quote(table)}")
    return None


def _delete_written(connection: BaseDatabaseWrapper, tracker: _WriteTracker) -> str | None:
    """쓴 표만 비운다. 해낸 것이 확인됐으면 None, 아니면 전체 flush 를 돌아야 하는 까닭."""
    if reason := _blocker(connection, tracker):
        return reason
    from django.db import transaction

    names, baseline = _flush.tables or [], _flush.baseline or {}
    # DDL 을 돌렸고 모양이 시작과 같으면 시작에 없던 표는 지금도 없다 — 시작에 있던 표만 비운다
    if set(tracker.tables) & set(names):
        with connection.cursor() as cursor:  # check_tenancy: allow — 시험 뒤처리의 비우기
            if connection.vendor == "mysql":
                cursor.execute("SET FOREIGN_KEY_CHECKS = 0")
            try:
                # PostgreSQL 의 외래 키는 커밋에서 확인(INITIALLY DEFERRED)이라 순서가 없다.
                with transaction.atomic(using=connection.alias):
                    if reason := _empty_written(connection, cursor, tracker, set(names)):
                        return reason
            finally:
                if connection.vendor == "mysql":
                    cursor.execute("SET FOREIGN_KEY_CHECKS = 1")
    if left := _mismatches(connection, names, baseline):
        return f"비운 뒤에도 시작과 다른 표(추적이 놓친 쓰기): {_listed(left)}"
    return None


def fast_flush(connection: BaseDatabaseWrapper, tracker: _WriteTracker) -> bool:
    """쓴 표만 비운다. 해낸 것이 확인됐으면 True, 아니면 False(호출한 쪽이 전체 flush 를 돈다)."""
    return _delete_written(connection, tracker) is None


def _unsupported(case: TransactionTestCase | type[TransactionTestCase]) -> str | None:
    """쓴 표만 비우기를 하지 않는 시험 선언. 없으면 None."""
    if set(case._databases_names(include_mirrors=False)) != {"default"}:  # type: ignore[union-attr]
        return "DB 를 여럿 쓰는 시험이다"
    for name in ("reset_sequences", "serialized_rollback"):
        if getattr(case, name):
            return f"{name} 시험이다"
    if case.available_apps is not None:
        return "available_apps 를 준 시험이다"
    return None


def _contents(connection: BaseDatabaseWrapper) -> dict[str, list[str]]:
    """모델 표마다 행 전체(정렬한 표현)."""
    quote = connection.ops.quote_name
    found = {}
    with connection.cursor() as cursor:  # check_tenancy: allow — 시험 확인은 표 전체를 본다
        for table in _flush.tables or []:
            cursor.execute(f"SELECT * FROM {quote(table)}")
            found[table] = sorted(
                repr([bytes(v) if isinstance(v, memoryview) else v for v in row])
                for row in cursor.fetchall()
            )
    return found


def _differences(before: dict[str, list[str]], after: dict[str, list[str]]) -> str:
    """내용이 달라진 표와 행 수, 보기 한 줄. 같으면 빈 문자열."""
    found = []
    for table, rows in before.items():
        if rows != after[table]:
            gone = Counter(rows) - Counter(after[table])
            new = Counter(after[table]) - Counter(rows)
            found.append(
                f"{table}(없어진 행 {gone.total()} · 생긴 행 {new.total()},"
                f" 보기 {next(iter(gone or new))[:200]})"
            )
    return "; ".join(found)


@contextmanager
def assert_fast_teardown() -> Iterator[None]:
    """블록 안의 쓰기가 실제 teardown 의 빠른 길로 끝나고, 모든 모델 표의 내용이 블록 앞과 같은지
    단언한다. `transaction=True`(`transactional_db`·`live_server`) 시험에서 첫 쓰기 앞에 연다::

        with assert_fast_teardown():
            Tenant.objects.create(slug="a", name="A")

    블록을 나갈 때 teardown 과 같은 비우기를 바로 돌린다 — 블록 안에서 쓴 행은 남지 않는다.
    어긋나면 `AssertionError` 가 표나 문장을 말한다.
    """
    from django.db import connections

    connection = connections["default"]
    tracker = _live_tracker
    if os.environ.get(_OFF) == "1":
        raise AssertionError(f"{_OFF}=1 이라 쓴 표만 비우기가 꺼져 있다")
    if connection.vendor not in _VENDORS:
        raise AssertionError(f"쓴 표만 비우기는 PostgreSQL·MySQL 에만 있다({connection.vendor})")
    if tracker is None or tracker.case is None:
        raise AssertionError(
            "transaction=True(transactional_db·live_server) 시험에서만 쓴다 — 루트 conftest 에"
            ' pytest_plugins = ["sandcorp_kit.core.db_testing"] 이 있어야 한다'
        )
    if tracker.tables or tracker.unread or tracker.ddl or tracker.migrations:
        raise AssertionError(
            "assert_fast_teardown 은 시험의 첫 쓰기 앞에서 연다 — 이미 쓴 것: "
            f"{_listed(tracker.tables) or tracker.unread or 'DDL·마이그레이션'}"
        )
    before = _contents(connection)
    yield
    if reason := _unsupported(tracker.case) or _delete_written(connection, tracker):
        raise AssertionError(f"teardown 이 빠른 길로 끝나지 않는다 — {reason}")
    if changed := _differences(before, _contents(connection)):
        # 추적이 못 본 쓰기가 남았다 — 다음 시험에 새지 않게 이 시험의 teardown 은 전체 flush
        tracker.unread = "assert_fast_teardown 이 남은 차이를 봤다"
        raise AssertionError(f"빠른 길로 비웠지만 표 내용이 쓰기 전과 다르다 — {changed}")


def _teardown_with_fast_flush(
    original: Callable[[TransactionTestCase], None],
) -> Callable[[TransactionTestCase], None]:
    def _fixture_teardown(self: TransactionTestCase) -> None:
        global _live_tracker
        from django.db import connections

        tracker = _live_tracker
        # 이 스레드의 비우기 문장은 세지 않는다. 다른 스레드의 쓰기는 비우는 동안에도 센다.
        for opened in connections.all(initialized_only=True):
            if _track in opened.execute_wrappers:
                opened.execute_wrappers.remove(_track)
        try:
            if tracker is None or _unsupported(self):
                flush_stats["full"] += 1
            elif fast_flush(connections["default"], tracker):
                flush_stats["fast"] += 1
                return
            else:
                flush_stats["fallback"] += 1
        finally:
            _live_tracker = None
        _flush.tables = _flush.baseline = _flush.schema = _flush.applied = None
        original(self)

    return _fixture_teardown


@pytest.fixture(autouse=True, scope="session")
def _kit_fast_transactional_teardown(django_test_environment: None) -> Generator[None]:
    """transactional 시험의 끝에서 전 테이블을 비우는 대신 시험이 쓴 표만 비운다(모듈 머리말)."""
    if os.environ.get(_OFF) == "1":
        yield
        return
    from django.db import connection, connections
    from django.db.backends.signals import connection_created
    from django.test import TransactionTestCase

    original_setup = TransactionTestCase._fixture_setup.__func__  # type: ignore[attr-defined]
    original_teardown = TransactionTestCase._fixture_teardown  # type: ignore[attr-defined]
    connection_created.connect(_attach_tracker, dispatch_uid="kit-fast-flush")

    def fixture_setup(cls: type[TransactionTestCase]) -> None:
        global _live_tracker
        # 추적은 fixtures 적재(`loaddata`)보다 먼저 건다 — 그 쓰기도 쓴 표다.
        if connection.vendor in _VENDORS:
            _flush_start(connection)
            _live_tracker = _WriteTracker(cls)
            for opened in connections.all(initialized_only=True):
                _attach_tracker(None, opened)
        original_setup(cls)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(TransactionTestCase, "_fixture_setup", classmethod(fixture_setup))
        patch.setattr(
            TransactionTestCase, "_fixture_teardown", _teardown_with_fast_flush(original_teardown)
        )
        yield
    connection_created.disconnect(dispatch_uid="kit-fast-flush")


def pytest_terminal_summary(terminalreporter: pytest.TerminalReporter) -> None:
    if any(flush_stats.values()):
        terminalreporter.write_line(
            f"transactional teardown — 쓴 표만 {flush_stats['fast']} · 전체 flush "
            f"{flush_stats['full'] + flush_stats['fallback']}(그 중 쓴 표만으로 안 되어 돌아간 것 "
            f"{flush_stats['fallback']})"
        )
