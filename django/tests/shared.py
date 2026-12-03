"""모듈 범위 공유 준비 틀(#192) — 같은 테넌트·사용자·멤버십을 시험마다 다시 만들지 않는다.

모듈에서 한 번만 DB 행을 만들어 두고(바깥 `atomic()`), 시험은 그 안에서 세이브포인트로 돈다.
`django.test.TestCase.setUpClass` 의 바깥 atomic 과 같은 꼴이다(pytest-django 의 시험별 `db` 와
호환).

    def _build_world() -> World:   # DB 행을 만든다. 시계·테넌트 같은 컨텍스트는 이 안에서만 건다.
        ...
        return World(...)

    @contextmanager
    def _enter_world(world: World) -> Iterator[World]:   # 시험마다 컨텍스트를 다시 건다.
        ...
        yield world

    world = shared_fixture(_build_world, _enter_world, name="world")

규칙(spec/testing.md):
- **DB 행만 공유한다.** 시계(`FixedClock`)·`with_tenant` 같은 컨텍스트 변수는 `enter` 가 시험마다
  건다.
- 시험에는 공유 값의 **깊은 복사**를 준다 — 메모리 변경(속성 대입·`refresh_from_db`)이 새지 않는다.
- 공유 표의 **지문**(표별 행 전체의 해시)을 만들어 두고 시험마다 끝난 뒤 같은지 본다. 다르면
  그 시험을 실패시키고(어느 시험이 새게 했는지 이름이 나온다) 공유를 닫는다(다음 시험이
  다시 만든다).
- transactional 시험·공유를 쓰지 않는 시험 앞에서는 공유를 닫는다(열린 바깥 트랜잭션 안에서
  도는 것을 막는다). 이때 `shared_fixture` 는 시험 몫으로 새로 만든다 — 지금까지의 함수 범위
  fixture 와 같다.
- 모듈이 끝나면 롤백한다. 별도 연결·스레드를 쓰는 시험은 공유 트랜잭션 안의 행이 보이지 않으므로
  transactional 로 두고 공유를 쓰지 않는다.

conftest 가 `pytest_configure` 에서 이 모듈을 플러그인으로 등록한다(없으면 건너뛴다).
"""

from __future__ import annotations

import copy
import hashlib
import re
import sys
from collections.abc import Callable, Generator
from contextlib import AbstractContextManager, nullcontext
from typing import Any

import pytest

_WRITE = re.compile(
    r"^\s*(?:INSERT\s+INTO|UPDATE|DELETE\s+FROM|REPLACE\s+INTO)\s+(?:ONLY\s+)?[`\"]?(\w+)[`\"]?",
    re.I,
)
_TRANSACTIONAL_FIXTURES = frozenset(
    {
        "transactional_db",
        "django_db_reset_sequences",
        "django_db_serialized_rollback",
        "live_server",
    }
)
_FAST_HASHER = "django.contrib.auth.hashers.MD5PasswordHasher"
_opened_key = pytest.StashKey[list["SharedRows[Any]"]]()
# 보안 기록은 별도 연결로 커밋돼 시험이 끝나도 남고(다음 시험 앞에서 conftest 의
# `_forget_security_log` 가 모두 지운다) 공유 준비가 만든 것도 그때 지워진다 — 지문은 보안 기록을 뺀
# 행만 본다.
_FINGERPRINT_FILTER = {
    "kit_audit_event": "kind <> 'security'",
    "kit_audit_chain_head": "chain NOT LIKE 'security:%'",
}


class _Tracker:
    """공유 준비가 쓴 표를 모은다(그 표가 지문 대상이다)."""

    def __init__(self) -> None:
        self.tables: set[str] = set()

    def __call__(self, execute: Any, sql: Any, params: Any, many: bool, context: Any) -> Any:
        found = _WRITE.match(sql if isinstance(sql, str) else str(sql))
        if found:
            self.tables.add(found.group(1))
        return execute(sql, params, many, context)


class SharedRows[T]:
    """모듈 하나의 공유 행 하나. `shared_fixture` 가 만든다."""

    def __init__(
        self,
        build: Callable[[], T],
        enter: Callable[[T], AbstractContextManager[Any]] | None,
        name: str,
        module: str,
    ) -> None:
        self.build = build
        self.enter = enter
        self.name = name
        self.module = module
        self.value: T | None = None
        self.tables: list[str] = []
        self.fingerprint: dict[str, str] = {}
        self._atomic: Any = None
        self._blocker: Any = None

    @property
    def is_open(self) -> bool:
        return self._atomic is not None

    # ── 열고 닫기 ──────────────────────────────────────────────────────────────
    def open(self, request: pytest.FixtureRequest) -> None:
        """바깥 atomic 을 열고 행을 만든다(시험의 `db` fixture 보다 먼저 — 시험의 세이브포인트가
        안쪽에 놓이게)."""
        if self.is_open:
            return
        self._blocker = request.getfixturevalue("django_db_blocker")
        with self._blocker.unblock():
            from django.db import connection, transaction
            from django.test import override_settings

            atomic = transaction.atomic()
            atomic.__enter__()
            tracker = _Tracker()
            connection.execute_wrappers.append(tracker)
            try:
                # 시험마다 거는 `_fast_password_hasher`(conftest)와 같은 해시 — 씨앗의 비밀번호를
                # 시험이 같은 해시로 확인한다. 공유 준비는 그 fixture 보다 먼저 돌아 그 밖이다.
                with override_settings(PASSWORD_HASHERS=[_FAST_HASHER]):
                    value = self.build()
            except BaseException:
                connection.execute_wrappers.remove(tracker)
                transaction.set_rollback(True)
                atomic.__exit__(None, None, None)
                raise
            connection.execute_wrappers.remove(tracker)
            self._atomic = atomic
            self.value = value
            self.tables = sorted(tracker.tables)
            self.fingerprint = self._fingerprint()

    def close(self) -> None:
        if self._atomic is None:
            return
        atomic, self._atomic, self.value = self._atomic, None, None
        with self._blocker.unblock():
            from django.db import transaction

            try:
                transaction.set_rollback(True)
                atomic.__exit__(None, None, None)
            except Exception:  # 연결이 이미 깨졌다 — 다음 열기가 새 트랜잭션에서 다시 만든다
                from django.db import connection

                connection.close()

    # ── 지문 ────────────────────────────────────────────────────────────────────
    def _fingerprint(self) -> dict[str, str]:
        """표마다 행 전체의 해시 — 행 수·값·갱신 열이 모두 들어간다(보안 기록은 뺀다)."""
        from django.db import connection

        quote = connection.ops.quote_name
        out: dict[str, str] = {}
        with connection.cursor() as cursor:
            for table in self.tables:
                where = _FINGERPRINT_FILTER.get(table)
                cursor.execute(
                    f"SELECT * FROM {quote(table)}{f' WHERE {where}' if where else ''} ORDER BY 1"
                )
                out[table] = hashlib.md5(repr(cursor.fetchall()).encode()).hexdigest()
        return out

    def changed(self) -> list[str]:
        """지금 지문이 만들 때와 다른 표(질의가 안 되면 `?`)."""
        try:
            with self._blocker.unblock():
                now = self._fingerprint()
        except Exception:
            return ["?"]
        return [t for t in self.tables if now.get(t) != self.fingerprint.get(t)]

    # ── 시험에 주는 값 ──────────────────────────────────────────────────────────────
    def fresh(self) -> T:
        """공유를 열지 않은 시험(transactional 등) 몫 — 지금 시험의 DB 에 새로 만든다."""
        return self.build()


_REGISTRY: dict[str, list[SharedRows[Any]]] = {}
_stack: list[SharedRows[Any]] = []


def shared_fixture[B, V](
    build: Callable[[], B],
    enter: Callable[[B], AbstractContextManager[V]] | None = None,
    *,
    name: str,
) -> Any:
    """모듈 범위로 `build()` 가 만든 행을 시험마다 깊은 복사로 주는 함수 범위 fixture 를 만든다.

    `enter(값)` 은 시험마다 컨텍스트(시계·테넌트)를 걸고 시험이 받을 값(로그인한 `Client` 같은
    메모리 객체)을 만드는 컨텍스트 관리자다 — 없으면 복사한 값을 그대로 준다. 모듈 안에서
    `이름 = shared_fixture(..., name="이름")` 로 둔다.
    """
    module = sys._getframe(1).f_globals["__name__"]
    shared: SharedRows[B] = SharedRows(build, enter, name, module)
    _REGISTRY.setdefault(module, []).append(shared)

    @pytest.fixture(name=name)
    def fixture(request: pytest.FixtureRequest, db: None) -> Generator[V]:
        if shared.is_open and shared.value is not None:
            value = copy.deepcopy(shared.value)
            used = request.node.stash.setdefault(_opened_key, [])
            if shared not in used:
                used.append(shared)
        else:
            value = shared.fresh()
        with enter(value) if enter is not None else nullcontext(value) as entered:
            yield entered  # type: ignore[misc]

    return fixture


# ── 훅 ───────────────────────────────────────────────────────────────────────────


def _is_transactional(item: pytest.Item) -> bool:
    marker = item.get_closest_marker("django_db")
    if marker is not None:
        try:
            from pytest_django.fixtures import validate_django_db

            transactional, reset_sequences, databases, serialized, _apps = validate_django_db(
                marker
            )
            if (
                transactional
                or reset_sequences
                or serialized
                or databases not in (None, {"default"})
            ):
                return True
        except Exception:
            return True
    return bool(_TRANSACTIONAL_FIXTURES & set(getattr(item, "fixturenames", ())))


def _close_from(index: int) -> None:
    for shared in reversed(_stack[index:]):
        shared.close()
    del _stack[index:]


def close_all() -> None:
    _close_from(0)


@pytest.hookimpl(tryfirst=True)
def pytest_fixture_setup(fixturedef: Any, request: pytest.FixtureRequest) -> None:
    """시험의 `db` fixture 가 돌기 바로 앞(시험 DB 는 이미 만들어졌다)에서 이 시험이 쓸 공유 행만
    열어 둔다 — 안 쓰거나 transactional 이면 닫는다. 시험의 세이브포인트가 공유 트랜잭션 안쪽에
    놓이게 하는 자리다. 감싸는 훅이 아니라 값을 돌려주지 않는 훅이라 fixture 마다의 비용이 작다."""
    if fixturedef.argname == "_django_db_helper":
        _prepare(request)


def _prepare(request: pytest.FixtureRequest) -> None:
    item = request.node
    module = getattr(item, "module", None)
    name = module.__name__ if module is not None else ""
    here = _REGISTRY.get(name, [])
    if _stack and _stack[0].module != name:
        close_all()
    wanted: list[SharedRows[Any]] = []
    if here and not _is_transactional(item):
        names = set(getattr(item, "fixturenames", ()))
        wanted = [s for s in here if s.name in names]
    # 스택 앞쪽부터 원하는 것이 아니면 거기서부터 닫는다(안쪽 트랜잭션부터 풀어야 한다).
    for index, shared in enumerate(_stack):
        if shared not in wanted:
            _close_from(index)
            break
    for shared in wanted:
        if shared not in _stack:
            shared.open(request)
            _stack.append(shared)


@pytest.hookimpl(wrapper=True)
def pytest_runtest_teardown(item: pytest.Item, nextitem: pytest.Item | None) -> Generator[None]:
    try:
        return (yield)
    finally:
        module = getattr(item, "module", None)
        following = getattr(nextitem, "module", None)
        if nextitem is None or following is not module:
            close_all()


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(
    item: pytest.Item, call: pytest.CallInfo[None]
) -> Generator[None, pytest.TestReport, pytest.TestReport]:
    report = yield
    if call.when == "teardown":
        for shared in item.stash.get(_opened_key, []):
            changed = shared.changed() if shared.is_open else []
            if changed:
                report.outcome = "failed"
                report.longrepr = (
                    f"이 시험이 모듈 공유 행({shared.name})을 바꿔 놓았다 — 공유 표 "
                    f"{', '.join(changed)} 의"
                    " 지문이 달라졌다. 롤백되지 않는 쓰기(별도 연결·commit·DDL)나 연결 닫기를 하는"
                    " 시험은 transactional 로 두고 공유를 쓰지 않는다."
                )
                shared.close()
                if shared in _stack:
                    _stack.remove(shared)
    return report


def pytest_sessionfinish(session: pytest.Session) -> None:
    close_all()
