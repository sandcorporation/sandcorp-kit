"""시험 하나의 본문 CPU 한도.

- call 단계의 CPU 시간(이 프로세스 + 자식 프로세스 + 문서 렌더러가 갈라 준 자식)만
  잰다. 벽시계가 아니다.
- 한도는 TEST_CPU_LIMIT(초, 기본 1.0, 0 이면 끔). CI 는 1.5.
- 시험마다 junit 속성 `cpu_seconds` 를 남긴다.
- 넘으면 한도를 올리지 말고 원인을 줄인다.
"""

import ast
import contextlib
import importlib.util
import os
import re
import resource
import sys
import threading
import time
from collections.abc import Generator
from pathlib import Path
from typing import Any

import pytest
from pytest_django import DjangoDbBlocker

_CPU_LIMIT_SECONDS = float(os.environ.get("TEST_CPU_LIMIT", "1.0"))
_spent_key = pytest.StashKey[float]()
# 시험 마감(유닉스 시각, 초). 넘으면 지금 시험을 마치고 멈춘다 — CI 작업 한도에 잘리기 전에
# pytest 가 정상으로 끝나 `--durations`·junit 이 남는다(#161). 비었거나 0 이면 끔.
_DEADLINE = float(os.environ.get("KIT_TEST_DEADLINE") or 0)


def _cpu_seconds() -> float:
    children = resource.getrusage(resource.RUSAGE_CHILDREN)
    # 문서 렌더러가 미리 띄운 프로세스에서 갈라 준 자식은 이 프로세스의 자식이 아니라
    # RUSAGE_CHILDREN 에 안 잡힌다 — 자식이 쓴 CPU 를 렌더러가 받아 둔 값으로 더한다.
    render = sys.modules.get("sandcorp_kit.documents.render")
    forked = float(render.forked_cpu_seconds()) if render is not None else 0.0
    return time.process_time() + children.ru_utime + children.ru_stime + forked


@pytest.hookimpl(wrapper=True)
def pytest_runtest_call(item: pytest.Item) -> Generator[None, None, None]:
    started = _cpu_seconds()
    try:
        return (yield)
    finally:
        item.stash[_spent_key] = _cpu_seconds() - started


def pytest_runtest_logfinish(nodeid: str, location: tuple[str, int | None, str]) -> None:
    # clock-allow — CI 작업 한도(유닉스 시각)와 견준다
    if _DEADLINE and time.time() > _DEADLINE and _session is not None:
        _session.shouldstop = (
            f"시험 마감(KIT_TEST_DEADLINE)을 넘어 {nodeid} 뒤에서 멈췄다 — 작업 한도 전에 끝내"
            " 느린 시험 목록(--durations)과 junit 을 남긴다"
        )


_session: pytest.Session | None = None


def pytest_sessionstart(session: pytest.Session) -> None:
    global _session
    _session = session


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(
    item: pytest.Item, call: pytest.CallInfo[None]
) -> Generator[None, pytest.TestReport, pytest.TestReport]:
    report = yield
    if report.when in ("setup", "call"):
        # 단계별 시간 — junit_report.py 가 setup·call·teardown 합과 모듈별 상위를 낸다(teardown 은
        # 벽시계에서 뺀 나머지). junitxml 은 teardown 보고서의 속성만 쓰므로 item 에 남긴다.
        item.user_properties.append((f"{report.when}_seconds", round(report.duration, 4)))
    spent = item.stash.get(_spent_key, None)
    if report.when == "call" and spent is not None:
        # junitxml 은 teardown 보고서의 user_properties 를 쓰므로 item 과 report 양쪽에 넣는다.
        item.user_properties.append(("cpu_seconds", round(spent, 3)))
        report.user_properties.append(("cpu_seconds", round(spent, 3)))
        if _CPU_LIMIT_SECONDS > 0 and spent > _CPU_LIMIT_SECONDS and report.passed:
            report.outcome = "failed"
            report.longrepr = (
                f"시험 본문이 CPU {spent:.2f}초를 썼다 — 한도 {_CPU_LIMIT_SECONDS:g}초"
                " (TEST_CPU_LIMIT). 원인을 찾아 줄인다; 한도를 늘리지 않는다."
            )
    return report


_security_writes_seen = 0


def _db_rank(item: pytest.Item) -> int:
    """0 롤백 시험 · 1 transactional 시험 · 2 DB 안 쓰는 시험."""
    from django.test import TestCase, TransactionTestCase

    cls = getattr(item, "cls", None)
    if cls is not None and issubclass(cls, TransactionTestCase):
        return 0 if issubclass(cls, TestCase) else 1
    marker = item.get_closest_marker("django_db")
    names = getattr(item, "fixturenames", [])
    transactional = "transactional_db" in names or "live_server" in names
    uses_db = "db" in names
    if marker is not None:
        uses_db = True
        args = {**dict(zip(("transaction", "reset_sequences"), marker.args, strict=False))}
        args.update(marker.kwargs)
        transactional = transactional or bool(
            args.get("transaction") or args.get("reset_sequences")
        )
    if transactional:
        return 1
    return 0 if uses_db else 2


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--kit-scope",
        choices=("all", "db", "nodb"),
        default=os.environ.get("KIT_TEST_SCOPE", "all"),
        help="all: 전부 · db: DB 에 닿는 시험만 · nodb: DB 에 닿지 않는 시험만(표시로 가른다)",
    )


# 표시 없이 DB 연결이 필요한 시험: 시스템 검사를 돌리거나(MySQL 은 서버 판을 묻는다) `manage.py` 를
# 서브프로세스로 띄우는 시험 모듈. 수집 때 `kit_db_connection` 표시를 달아 DB 칸으로 보낸다.
_CHECK_RUNNERS = (
    "run_checks",
    "readyz",
    "manage.py",
    'call_command("check"',
    "import_module(",
    "django.setup",
)
_runs_checks_cache: dict[str, bool] = {}


def _runs_system_checks(item: pytest.Item) -> bool:
    path = str(item.path)
    if path not in _runs_checks_cache:
        try:
            text = Path(path).read_text(encoding="utf-8")
        except OSError:
            text = ""
        _runs_checks_cache[path] = any(token in text for token in _CHECK_RUNNERS)
    return _runs_checks_cache[path]


def _touches_db(item: pytest.Item) -> bool:
    return _db_rank(item) != 2 or item.get_closest_marker("kit_db_connection") is not None


_scope_counts: list[int] = [0, 0]


def pytest_report_collectionfinish(config: pytest.Config) -> str | None:
    scope = config.getoption("kit_scope")
    if scope == "all":
        return None
    return f"kit-scope {scope}: 도는 시험 {_scope_counts[0]} · 뺀 시험 {_scope_counts[1]}"


def _scope_split(
    items: list[pytest.Item], scope: str
) -> tuple[list[pytest.Item], list[pytest.Item]]:
    """(돌릴 것, 뺄 것). DB 에 닿는지는 표시(`_db_rank`)로만 가른다 — 손으로 적은 목록이 없다.
    DB 칸(`db`)과 DB 없는 쪽(`nodb`)은 서로소이고 합이 전체(`all`)다."""
    if scope == "all":
        return items, []
    run = [item for item in items if _touches_db(item) == (scope == "db")]
    kept = {id(item) for item in run}
    return run, [item for item in items if id(item) not in kept]


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """DB 를 안 쓰는 시험을 맨 앞에 둔다 — CI 는 DB 기동·덤프 싣기가 끝나길 기다려야 하는데
    (MySQL 8.0 은 시험 시작이 PostgreSQL 보다 10초 늦다) 그 동안 DB 없는 시험을 먼저 돌린다.
    무작위 순서(`--random-order`)를 켜도 pytest-django 의 순서(Django 와 같다: 롤백 시험 →
    transactional 시험)는 지킨다 — transactional 시험의 flush 가 마이그레이션 자료
    (`kit_core_opssettings` 전역 행 등)를 지우므로 그 뒤에 도는 롤백 시험이 이 행에 기대면 안 된다.
    섞는 것은 그 묶음 안에서만이다(안정 정렬이라 섞이지 않은 실행에서는 아무것도 바꾸지 않는다).

    `--kit-scope`(`KIT_TEST_SCOPE`): DB 칸은 DB 에 닿는 시험만, DB 없는 시험은 한 칸에서만 돈다."""
    for item in items:
        if _db_rank(item) == 2 and _runs_system_checks(item):
            item.add_marker("kit_db_connection")
    before = {item.nodeid for item in items}
    run, dropped = _scope_split(items, config.getoption("kit_scope"))
    ran = {item.nodeid for item in run}
    left = {item.nodeid for item in dropped}
    if ran | left != before or ran & left:  # 가른 두 쪽의 합이 전체이고 겹치지 않아야 한다
        raise pytest.UsageError(
            "--kit-scope 가 시험 집합을 나누지 못했다 — 합이 전체와 다르거나 겹친다"
        )
    _scope_counts[:] = [len(run), len(dropped)]
    if dropped:
        config.hook.pytest_deselected(items=dropped)
    items[:] = run

    # DB 표시 없는 시험 중 맨 뒤: 문서를 렌더링하는 시험(apt 설치를 기다린다)과 DB 연결이 필요한
    # 시험(앞 시험이 연결을 열어 둬야 통과한다).
    def key(item: pytest.Item) -> int:
        rank = _db_rank(item)
        if rank != 2:
            return rank
        late = _renders_documents(item) or item.get_closest_marker("kit_db_connection")
        return 2 if late else -1

    items.sort(key=key)


_db_awaited = False


def pytest_configure(config: pytest.Config) -> None:
    """모듈 범위 공유 준비 틀(`tests/shared_rows.py`, #192)을 플러그인으로 건다. 틀이 없는 곳
    (납품 묶음)은 건너뛴다."""
    config.addinivalue_line(
        "markers",
        "kit_db_connection: DB 표시 없이 DB 연결이 필요한 시험(수집 때 달린다) — DB 칸에서 돈다",
    )
    try:
        from tests import shared_rows as shared
    except ImportError:
        return
    config.pluginmanager.register(shared, "kit-shared-rows")


@pytest.fixture(scope="session")
def kit_and_demo_parsed() -> dict[Path, tuple[str, ast.Module]]:
    """`src`·`example` 의 파일 원문·구문 트리 — 저장소를 훑는 검사 시험(`tools/check_*.py`)이
    나눠 쓴다. 세션에 한 번만 읽고 파싱한다(시험 본문 CPU 한도에 들어가지 않는 준비)."""
    root = Path(__file__).resolve().parent
    spec = importlib.util.spec_from_file_location(
        "check_parse_shared", root.parent / "tools" / "check_tenancy.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    parsed: dict[Path, tuple[str, ast.Module]] = module.parse_paths(
        [root / "src", root / "example"]
    )
    return parsed


@pytest.fixture(scope="session")
def transitions_parsed() -> tuple[dict[Path, str], dict[Path, ast.Module]]:
    """`check_transitions.py` 가 읽는 `src`·`example`(`django/` 기준 상대 경로) — 세션에 한 번만
    읽고 파싱한다(시험 본문 CPU 한도에 들어가지 않는 준비)."""
    root = Path(__file__).resolve().parent
    spec = importlib.util.spec_from_file_location(
        "check_transitions_shared", root.parent / "tools" / "check_transitions.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    here = Path.cwd()
    os.chdir(root)
    try:
        parsed: tuple[dict[Path, str], dict[Path, ast.Module]] = module.parse_paths(
            [Path("src"), Path("example")]
        )
    finally:
        os.chdir(here)
    return parsed


@pytest.fixture(scope="session")
def _security_forget_alias(django_db_setup: None) -> Generator[str]:
    """보안 기록 지우기용 별도 연결의 별칭 — 세션 동안 한 번만 연다(건마다 새로 열면 몇 ms, #192).
    시험 DB 를 지우기 전에 닫도록 `django_db_setup` 에 의존한다."""
    from django.db import DEFAULT_DB_ALIAS, connections
    from django.db.utils import load_backend

    default = connections[DEFAULT_DB_ALIAS]
    if default.vendor == "sqlite":
        yield DEFAULT_DB_ALIAS
        return
    settings_dict = dict(default.settings_dict)
    alias = "kit_forget_security"
    wrapper = load_backend(settings_dict["ENGINE"]).DatabaseWrapper(settings_dict, alias)
    connections[alias] = wrapper
    try:
        yield alias
    finally:
        wrapper.close()
        del connections[alias]


@pytest.fixture(autouse=True)
def _forget_security_log(
    request: pytest.FixtureRequest, django_db_blocker: DjangoDbBlocker
) -> None:
    """보안 기록은 별도 연결로 커밋돼 시험 트랜잭션을 롤백해도 남는다(PostgreSQL·MySQL).

    앞 시험이 남긴 것을 이 시험 전에 지운다. 별도 연결 쓰기가 없었으면 아무것도 하지 않는다.
    """
    global _security_writes_seen
    from sandcorp_kit.audit.security import separate_writes

    if separate_writes() == _security_writes_seen:
        return
    from contextlib import contextmanager

    from sandcorp_kit.audit import testing

    alias = request.getfixturevalue("_security_forget_alias")

    @contextmanager
    def kept() -> Generator[str]:
        yield alias

    with django_db_blocker.unblock(), pytest.MonkeyPatch.context() as patch:
        patch.setattr(testing, "security_connection", kept)
        testing.forget_committed_security_log()
    _security_writes_seen = separate_writes()


@pytest.fixture(autouse=True)
def _fast_password_hasher() -> Generator[None, None, None]:
    """시험에서만 빠른 해시. 운영 설정은 Django 기본을 쓴다. 시험마다 거는 이 겹은 시험이 `settings`
    를 직접 대입한 것도 시험 끝에 같이 걷어 주는 격리 그물이기도 하다 — 세션에 한 번만 걸면 그
    대입이 뒤 시험으로 샌다(무작위 순서에서 드러났다, #192)."""
    from django.test import override_settings

    with override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"]):
        yield


@pytest.fixture(autouse=True, scope="session")
def _guarded_locmem_mail(django_test_environment: None) -> None:
    """Django 시험 환경은 메일 연결을 locmem 으로 바꾼다 — 키트 가드(`GuardedBackend`)로 다시 감싸고
    원래 백엔드 자리에 locmem 을 둔다. 배포 설정과 같은 길로 시험한다(kit_core.E141)."""
    import django
    from django.conf import settings

    guarded = "sandcorp_kit.core.mail.GuardedBackend"
    locmem = "django.core.mail.backends.locmem.EmailBackend"
    settings.SANDCORP_KIT["EMAIL_BACKEND"] = locmem
    if django.VERSION >= (6, 1) and hasattr(settings, "MAILERS"):
        settings.MAILERS = {alias: {"BACKEND": guarded} for alias in settings.MAILERS}
    else:
        settings.EMAIL_BACKEND = guarded


def _keep_testing(*, setting: str, value: object, enter: bool, **kwargs: object) -> None:
    """시험이 `SANDCORP_KIT` 를 통째로 바꿔도 `TESTING` 을 잃지 않게 채운다(명시한 값은 그대로).
    받은 딕셔너리는 시험 모듈 상수일 수 있어 고치지 않고 사본을 건다."""
    if setting == "SANDCORP_KIT" and enter and isinstance(value, dict) and "TESTING" not in value:
        from django.conf import settings

        settings.SANDCORP_KIT = {**value, "TESTING": True}


@pytest.fixture(autouse=True, scope="session")
def _kit_testing(django_test_environment: None) -> None:
    """키트·데모 시험 settings 는 `TESTING`(override·isolated() 허용, 「fake 허용」 겸함)."""
    from django.conf import settings
    from django.test.signals import setting_changed

    settings.SANDCORP_KIT["TESTING"] = True
    setting_changed.connect(_keep_testing, dispatch_uid="sandcorp-kit-testing")


# 워커 한 바퀴에 jobs 단계(등록 작업 계획·집기·실행)가 필요한 시험 — 파일 이름 또는 `파일::시험`.
# 납품 묶음(고객 저장소 꼴)은 이 conftest 를 싣지 않고 `example/tests` 를 그대로 가져가므로
# 표지(marker)가 아니라 이 목록으로 가린다(묶음의 pytest 가 모르는 표지는 수집 오류다).
_JOBS_STEP_TESTS = (
    "test_jobs.py",
    "test_booking_expiry.py",
    "test_core_ops_read.py::test_kit_jobs_tenant_sub_runs_each_open_scope",
)


@pytest.fixture(autouse=True)
def _worker_without_jobs_step(request: pytest.FixtureRequest) -> Generator[None]:
    """워커 한 바퀴의 jobs 몫(`jobs.runner.step`)은 시험마다 빈 DB 에서 등록 작업 17 개를
    계획·집기·실행해 질의 200 개·0.2초를 쓴다 — 워커를 outbox 때문에 부르는 시험(수백 건)이
    전부 치렀고 전체 시험 시간의 약 30% 였다. 작업(jobs)을 다루는 시험(`_JOBS_STEP_TESTS`)만
    켠다. 계획·집기·실행은 `jobs.runner` 를 직접 부르는 시험이 그대로 본다."""
    from sandcorp_kit.core import worker
    from sandcorp_kit.jobs import runner

    node = request.node.nodeid.rsplit("/", 1)[-1]
    if any(node.startswith(name) for name in _JOBS_STEP_TESTS):
        yield
        return
    # 목록 객체를 잡아 둔다 — 시험이 `monkeypatch` 로 속성을 바꿨다면 해제 순서상 그 전에 닿는다.
    steps = worker._extra_steps
    saved = list(steps)
    steps[:] = [step for step in saved if step is not runner.step]
    try:
        yield
    finally:
        steps[:] = saved


# 문서 렌더러의 HarfBuzz 부분집합 라이브러리(apt, CI 가 백그라운드로 설치)를 기다리는 문.
# WeasyPrint 는 import 때 이 라이브러리를 찾으니 렌더러 자식을 띄우기 전에만 끝나 있으면 된다 —
# 시험 시작 앞이 아니라 첫 자식을 띄우는 자리(`render._env()`, 세 곳이 모두 부른다)에서
# 기다려 그 사이 다른 시험이 먼저 돈다(#192). `KIT_TEST_APT_STATUS=<상태 파일>` 이 있을 때만
# 기다린다(CI: `$RUNNER_TEMP/apt.status`). 설치가 실패했으면 그 자리의 시험이 실패한다(조용히 느린
# 길로 넘어가지 않는다).
_APT_WAIT_SECONDS = 120
_apt_lock = threading.Lock()
_apt_outcome: str | None = None  # None: 아직, "": 설치됨, 그 밖: 실패 사유


def _await_documents_runtime() -> None:
    global _apt_outcome
    target = os.environ.get("KIT_TEST_APT_STATUS")
    if not target:
        return
    with _apt_lock:
        if _apt_outcome is None:
            status = Path(target)
            deadline = time.monotonic() + _APT_WAIT_SECONDS
            code = ""
            # 파일이 만들어져도 내용이 쓰이기 전일 수 있다(`echo $? > 파일`) — 코드가 보일 때까지.
            while time.monotonic() < deadline:
                code = status.read_text().strip() if status.exists() else ""
                if code:
                    break
                # wait-allow — 다른 프로세스가 쓰는 상태 파일은 사건으로 받을 길이 없다
                time.sleep(0.05)
            if code == "0":
                _apt_outcome = ""
            elif not code:
                _apt_outcome = f"apt 설치가 {_APT_WAIT_SECONDS}초 안에 끝나지 않았다"
            else:
                log = status.with_name("apt.log")
                tail = log.read_text(errors="replace")[-2000:] if log.exists() else ""
                _apt_outcome = f"apt 설치가 실패했다(종료 {code}): {tail}"
    if _apt_outcome:
        raise RuntimeError(_apt_outcome)


_renderer_modules: dict[str, bool] = {}


def _renders_documents(item: pytest.Item) -> bool:
    """이 시험 모듈이 문서 렌더러를 쓰는가(모듈 원문에 `documents` 가 보이면) — 모듈마다 한 번만."""
    module = getattr(item, "module", None)
    path = getattr(module, "__file__", None)
    if path is None:
        return False
    if path not in _renderer_modules:
        try:
            text = Path(path).read_text(encoding="utf-8")
        except OSError:
            text = ""
        _renderer_modules[path] = "documents" in text
    return _renderer_modules[path]


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtest_protocol(
    item: pytest.Item, nextitem: pytest.Item | None
) -> Generator[None, object, object]:
    """문서를 렌더링하는 시험 모듈의 시험은 apt 설치(`_await_documents_runtime`)가 끝난 뒤 시작한다.
    `pytest-timeout`(시험 하나 10초)의 시계가 돌기 전에 기다려, 무작위 순서로 문서 시험이 일찍 와도
    기다림이 시험 시간에 들지 않는다(#192). 설치가 실패했으면 여기서는 넘기고, 렌더러 자식을 띄우는
    자리의 문이 그 시험을 실패시킨다."""
    global _db_awaited
    if not _db_awaited and _db_rank(item) != 2:
        # DB 를 쓰는 첫 시험 앞에서 DB 기동·덤프 싣기를 기다린다 — DB 없는 시험이 그 동안 먼저 돈다
        # (`pytest_collection_modifyitems`). MySQL 8.0 은 기동이 PostgreSQL 보다 10초 늦다(#161).
        _db_awaited = True
        _wait_db_port()
        _await_file(os.environ.get("KIT_TEST_DB_TEMPLATE_STATUS"), _DB_BUILD_SECONDS)
        _prestart()
        # 시험 DB 만들기(전체 마이그레이션)도 시험 시계 밖에서 치른다. 안 그러면 DB 를 쓰는 첫
        # 시험의 setup 에 붙어 pytest-timeout 10초를 쓰고, 붐비는 러너(납품 묶음 두 칸이 한
        # 러너)에서 넘어 뒤따르는 시험 전부가 오류가 된다(#361). 이 시험의 setup 을 여기서 먼저
        # 치른다 — 이어지는 진짜 setup 은 쌓인 상태를 건너뛰고, 실패했으면 그 실패를 다시 던져
        # 시험의 오류로 남는다.
        with contextlib.suppress(Exception):
            item.session._setupstate.setup(item)  # type: ignore[attr-defined]
    if _renders_documents(item):
        with contextlib.suppress(RuntimeError):
            _await_documents_runtime()
    return (yield)


def pytest_runtest_setup(item: pytest.Item) -> None:
    """문서를 렌더링하는 시험 모듈의 첫 시험 앞(시험 본문 CPU 한도 밖)에서 렌더러를 미리 띄운다.
    렌더러는 WeasyPrint 를 적재하느라 첫 렌더링이 1~1.5초(CI) 걸린다 — 미리 띄워 두면 다른
    프로세스에서 일이 먼저 끝나 있다(시험이 죽이거나 내려도 다음 렌더링이 새로 띄운다)."""
    if not _renders_documents(item):
        return
    from sandcorp_kit.documents import render

    if render._use_forkserver():
        render._get_forkserver()


@pytest.fixture(autouse=True, scope="session")
def _prestarted_renderer(_kit_testing: None) -> Generator[None]:
    """렌더러 자식을 띄우는 세 곳(`render._env()`)에 apt 설치 기다림 문을 걸고 끝에서 내린다."""
    from sandcorp_kit.documents import render

    original_env = render._env

    def gated_env() -> dict[str, str]:
        _await_documents_runtime()
        return original_env()

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(render, "_env", gated_env)
        yield
        render.stop_forkserver()


@pytest.fixture(autouse=True, scope="session")
def _cached_pem_loading() -> Generator[None]:
    """같은 PEM 을 읽는 데 RSA 2048 은 11ms 다 — 시험은 고정 키를 시험마다 새로 넣고 서명
    때마다 읽어 전체 시험의 3% 를 썼다. 시험에서만 (PEM, 알고리즘) 별로 한 번만 읽는다
    (키 객체는 바뀌지 않는다)."""
    import functools

    from sandcorp_kit.auth import keys

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(keys, "_load", functools.cache(keys._load))
        yield


@pytest.fixture(autouse=True, scope="session")
def _cached_django_model_check(django_test_environment: None) -> Generator[None]:
    """`run_checks()` 를 부르는 점검 시험 226번이 매번 Django 내장 모델 점검(`check_all_models`,
    모델 전부의 필드·색인·제약 훑기)을 20ms 씩 다시 돌렸다. 같은 모델 집합이면 결과가 같으므로
    (필드 정의는 시험 중 바뀌지 않는다) 모델 집합·DB 별칭별로 한 번만 돌린다. 키트 점검(`kit_` id)
    은 따로 등록돼 있어 그대로 매번 돈다."""
    from django.apps import apps
    from django.core.checks import registry
    from django.core.checks.model_checks import check_all_models

    seen: dict[tuple[object, ...], list[Any]] = {}

    def cached(app_configs: Any, **kwargs: Any) -> list[Any]:
        if app_configs is not None:
            return list(check_all_models(app_configs, **kwargs))
        key = (tuple(apps.get_models()), tuple(kwargs.get("databases") or ()))
        if key not in seen:
            seen[key] = check_all_models(app_configs, **kwargs)
        return list(seen[key])

    registered: Any = registry.registry.registered_checks
    cached.tags = check_all_models.tags  # type: ignore[attr-defined]
    registered.discard(check_all_models)
    registered.add(cached)
    try:
        yield
    finally:
        registered.discard(cached)
        registered.add(check_all_models)


# ── transactional 시험의 teardown: 쓴 표만 비운다(#192) ──────────────────────────────────────────
# `transaction=True` 시험은 끝에 전 테이블 TRUNCATE 와 post_migrate(ContentType·권한 다시 만들기)를
# 돈다 — 시험당 약 70ms. 시험 중 모든 연결의 `execute_wrapper` 로 쓴 표(INSERT·UPDATE·DELETE)를 모아
# 끝에서 그 표만 DELETE 하고, 아래 어느 하나면 지금까지 하던 전체 flush 로 돌아간다(상태는 늘 같다):
#  - 해석 못 한 문장·COPY·여러 DB·`reset_sequences`·`serialized_rollback`·`available_apps`
#    ·PostgreSQL/MySQL 밖
#  - DDL(CREATE·ALTER·DROP)을 돌렸는데 끝난 뒤 표·칸 모양이 시작 때와 다르다(마이그레이션 되돌림
#    시험이 제 자리로 돌려놓았으면 쓴 표만 비운다. `django_migrations` 에 쓴 것은 행 수를 대조한다)
#  - 시작 때 이미 행이 있던 표(ContentType·권한·전역 역할)를 시험이 썼다
#  - 비운 뒤 확인(표마다 EXISTS·시작 때 행 수 대조 질의 하나)이 어긋났다 — 추적이 놓친 쓰기
# 전체 flush 를 돈 뒤에는 시작 상태를 다음 시험에서 다시 잰다.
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


class _WriteTracker:
    """연결 `execute_wrapper` — 쓴 표를 모은다. 해석 못 한 문장이 있으면 `exact` 가 거짓이다."""

    def __init__(self) -> None:
        self.tables: set[str] = set()
        self.exact = True
        self.migrations = False  # 마이그레이션 적용 기록(`django_migrations`)을 썼다
        self.ddl = False  # DDL 을 돌렸다 — 끝난 뒤 표·칸 모양이 시작과 같아야 쓴 표만 비운다
        self.active = True

    def __call__(self, execute: Any, sql: Any, params: Any, many: bool, context: Any) -> Any:
        if self.active:
            text = sql if isinstance(sql, str) else str(sql)
            found = _FLUSH_WRITE.match(text)
            if found:
                if found.group(1) == "django_migrations":
                    self.migrations = True  # 모델 표가 아니다 — 끝에서 행 수만 대조
                else:
                    self.tables.add(found.group(1))
            elif _FLUSH_DDL.match(text):
                self.ddl = True
            elif not _FLUSH_READ.match(text):
                self.exact = False
        return execute(sql, params, many, context)


class _FlushState:
    tables: list[str] | None = None  # 모델 표 이름(DDL 을 보면 다시 잰다)
    baseline: dict[str, int] | None = None  # 시험 시작 때 행이 있던 표 → 행 수
    schema: frozenset[tuple[Any, ...]] | None = None  # 시작 때 (표, 칸, 형, NULL 허용) 모음
    applied: int | None = None  # 시작 때 적용된 마이그레이션 수


_flush = _FlushState()


def _counts(connection: Any, names: list[str]) -> dict[str, int]:
    """행이 있는 표와 행 수."""
    quote = connection.ops.quote_name
    sql = " UNION ALL ".join(f"SELECT '{t}', COUNT(*) FROM {quote(t)}" for t in names)
    with connection.cursor() as cursor:
        cursor.execute(sql)
        return {name: int(count) for name, count in cursor.fetchall() if count}


def _mismatches(connection: Any, names: list[str], baseline: dict[str, int]) -> list[str]:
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
    with connection.cursor() as cursor:
        cursor.execute(" UNION ALL ".join(parts))
        return [row[0] for row in cursor.fetchall()]


def _schema(connection: Any) -> frozenset[tuple[Any, ...]]:
    """지금 DB 의 표·칸 모양 — DDL 시험이 제 자리로 돌려놓았는지 대조한다."""
    where = "DATABASE()" if connection.vendor == "mysql" else "current_schema()"
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT table_name, column_name, data_type, is_nullable "
            f"FROM information_schema.columns WHERE table_schema = {where}"
        )
        return frozenset(tuple(row) for row in cursor.fetchall())


def _applied_count(connection: Any) -> int:
    with connection.cursor() as cursor:
        cursor.execute("SELECT COUNT(*) FROM django_migrations")
        return int(cursor.fetchone()[0])


def _flush_start(connection: Any) -> None:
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


def fast_flush(connection: Any, tracker: _WriteTracker) -> bool:
    """쓴 표만 비운다. 해낸 것이 확인됐으면 True, 아니면 False(호출한 쪽이 전체 flush 를 돈다)."""
    names, baseline = _flush.tables, _flush.baseline
    if (
        names is None
        or baseline is None
        or not tracker.exact
        or connection.vendor not in ("postgresql", "mysql")
        or not (tracker.tables <= set(names) or tracker.ddl)
        or tracker.tables & set(baseline)
        or (tracker.ddl and _schema(connection) != _flush.schema)
        or (tracker.migrations and _applied_count(connection) != _flush.applied)
    ):
        return False
    from django.db import transaction

    quote = connection.ops.quote_name
    # DDL 을 돌렸고 모양이 시작과 같으면 시작에 없던 표는 지금도 없다 — 시작에 있던 표만 비운다
    targets = sorted(tracker.tables & set(names))
    if targets:
        with connection.cursor() as cursor:
            if connection.vendor == "mysql":
                cursor.execute("SET FOREIGN_KEY_CHECKS = 0")
            try:
                # PostgreSQL 의 외래 키는 커밋에서 확인(INITIALLY DEFERRED)이라 순서가 없다.
                with transaction.atomic(using=connection.alias):
                    for table in targets:
                        cursor.execute(f"DELETE FROM {quote(table)}")
            finally:
                if connection.vendor == "mysql":
                    cursor.execute("SET FOREIGN_KEY_CHECKS = 1")
    return not _mismatches(connection, names, baseline)


def _teardown_with_fast_flush(original: Any) -> Any:
    def _fixture_teardown(self: Any) -> None:
        from django.db import connections

        tracker: _WriteTracker | None = getattr(self, "_kit_tracker", None)
        self._kit_tracker = None
        if tracker is not None:
            tracker.active = False
            for opened in connections.all(initialized_only=True):
                if tracker in opened.execute_wrappers:
                    opened.execute_wrappers.remove(tracker)
        usable = (
            tracker is not None
            and set(self._databases_names(include_mirrors=False)) == {"default"}
            and not self.reset_sequences
            and not self.serialized_rollback
            and self.available_apps is None
        )
        if usable and tracker is not None:
            if fast_flush(connections["default"], tracker):
                flush_stats["fast"] += 1
                return
            flush_stats["fallback"] += 1
        else:
            flush_stats["full"] += 1
        _flush.tables = _flush.baseline = _flush.schema = _flush.applied = None
        original(self)

    return _fixture_teardown


_live_tracker: _WriteTracker | None = None


def _attach_tracker(sender: object, connection: Any, **kwargs: object) -> None:
    """시험 중 새로 열린 연결(스레드)도 쓴 표를 센다."""
    if _live_tracker is not None and _live_tracker.active:
        connection.execute_wrappers.append(_live_tracker)


@pytest.fixture(autouse=True, scope="session")
def _fast_transactional_teardown(django_test_environment: None) -> Generator[None]:
    """transactional 시험의 끝에서 전 테이블을 비우는 대신 시험이 쓴 표만 비운다(위 주석).
    `KIT_TEST_FULL_FLUSH=1` 이면 끈다(비교·진단용)."""
    if os.environ.get("KIT_TEST_FULL_FLUSH") == "1":
        yield
        return
    from django.db import connection, connections
    from django.db.backends.signals import connection_created
    from django.test import TransactionTestCase

    original_setup = TransactionTestCase._fixture_setup.__func__  # type: ignore[attr-defined]
    original_teardown = TransactionTestCase._fixture_teardown  # type: ignore[attr-defined]
    connection_created.connect(_attach_tracker, dispatch_uid="kit-fast-flush")

    def fixture_setup(cls: Any) -> None:
        global _live_tracker
        # 추적은 fixtures 적재(`loaddata`)보다 먼저 건다 — 그 쓰기도 쓴 표다.
        if connection.vendor in ("postgresql", "mysql"):
            _flush_start(connection)
            tracker = _WriteTracker()
            _live_tracker = tracker
            for opened in connections.all(initialized_only=True):
                opened.execute_wrappers.append(tracker)
            cls._kit_tracker = tracker
        original_setup(cls)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(TransactionTestCase, "_fixture_setup", classmethod(fixture_setup))
        patch.setattr(
            TransactionTestCase, "_fixture_teardown", _teardown_with_fast_flush(original_teardown)
        )
        yield
    connection_created.disconnect(dispatch_uid="kit-fast-flush")


_DB_WAIT_SECONDS = 120
_DB_BUILD_SECONDS = 60


def _wait_db_port() -> float:
    """`KIT_TEST_WAIT_DB=<호스트:포트>` 의 TCP 포트가 열릴 때까지 기다린다(없으면 바로 돌아온다).
    초기화 중의 임시 서버는 소켓만 열고 TCP 를 열지 않는다(MySQL·PostgreSQL 공식 이미지) — 열렸으면
    준비가 끝난 것이다. 마감(단조 시각)을 돌려준다."""
    deadline = time.monotonic() + _DB_WAIT_SECONDS
    target = os.environ.get("KIT_TEST_WAIT_DB")
    if not target:
        return deadline
    import socket

    host, port = target.rsplit(":", 1)
    while True:
        try:
            with socket.create_connection((host, int(port)), timeout=1):
                return deadline
        except OSError:
            if time.monotonic() > deadline:
                raise RuntimeError(f"시험 DB 가 120초 안에 뜨지 않았다: {target}") from None
            # wait-allow — 뜨는 중인 DB 포트를 다시 재는 간격
            time.sleep(0.2)


def pytest_collection_finish(session: pytest.Session) -> None:
    """DB 기동 기다리기는 DB 를 쓰는 첫 시험 앞으로 미뤘다(`pytest_runtest_protocol`)."""
    if not session.config.option.collectonly:
        _load_urlconf()
    _quiet_gc()
    if not session.config.option.collectonly:
        global _prestart_modules
        _prestart_modules = {getattr(item, "module", None) for item in session.items}


_prestart_modules: set[object] = set()


def _prestart() -> None:
    """긴 준비(서브프로세스)를 먼저 띄워 시험과 겹치게 한다. 서브프로세스도 DB 에 연결한다
    (MySQL 은 검사가 서버 판을 묻는다) — DB 기동을 기다린 직후에 띄운다."""
    for module in _prestart_modules:
        start = getattr(module, "kit_prestart", None)
        if callable(start):
            start()


def _load_urlconf() -> None:
    """URLconf 는 첫 요청에서야 읽힌다 — 그 비용(라우터 import)을 처음 요청을 보내는 시험 하나가
    내지 않게 시험 밖에서 읽는다."""
    from django.urls import get_resolver

    assert get_resolver().url_patterns


def _quiet_gc() -> None:
    """수집 뒤 읽어 둔 모듈·모델은 순환 GC 가 훑지 않게 얼리고(`gc.freeze`), 젊은 세대 수거를 드물게
    한다. 시험 DB 생성(마이그레이션 상태 렌더링)과 시험 본문이 객체를 많이 만들어 순환 GC 가
    도는 몫을 줄인다(전체 실행에서 약 3%, #253).
    `KIT_TEST_GC=1` 이면 건드리지 않는다(비교·진단용)."""
    import gc

    if os.environ.get("KIT_TEST_GC") == "1":
        return
    gc.collect()
    gc.freeze()
    gc.set_threshold(100_000, 20, 100)


@pytest.fixture(scope="session")
def django_db_modify_db_settings(
    django_db_modify_db_settings: None, django_db_blocker: DjangoDbBlocker
) -> None:
    """`KIT_TEST_WAIT_DB` 이면 시험 DB 를 만들기 전에 실제 연결이 될 때까지 다시 잰다(포트는 수집
    뒤에 이미 열려 있다). CI 는 DB 기동과 pytest 기동·수집을 겹친다(#161).
    `KIT_TEST_DB_TEMPLATE=1` 이면 시험 DB 를 템플릿(PostgreSQL)·덤프(MySQL)에서 만든다
    (tests/db_template.py). `KIT_TEST_DB_TEMPLATE_STATUS=<파일>` 은 덤프 되살리기(tools/pgtpl.sh·
    mytpl.sh)가 끝날 때 생긴다."""
    from django.db import connection

    if os.environ.get("KIT_TEST_WAIT_DB"):
        deadline = _wait_db_port()
        with django_db_blocker.unblock():
            while True:
                try:
                    connection.ensure_connection()
                    connection.close()
                    break
                except Exception:
                    if time.monotonic() > deadline:
                        raise
                    time.sleep(0.2)  # wait-allow — DB 가 뜰 때까지 다시 재는 간격
    if os.environ.get("KIT_TEST_DB_TEMPLATE") and connection.vendor in ("postgresql", "mysql"):
        from tests import db_template

        _await_file(os.environ.get("KIT_TEST_DB_TEMPLATE_STATUS"))
        use = db_template.use if connection.vendor == "postgresql" else db_template.use_mysql
        with django_db_blocker.unblock():
            use(connection)


@pytest.fixture(scope="session")
def django_db_keepdb(django_db_keepdb: bool) -> bool:
    """MySQL 덤프 길에서는 이미 만들어진 시험 DB 를 그대로 쓴다(지우고 다시 만들면 헛일이다)."""
    from django.db import connection

    return django_db_keepdb or bool(
        os.environ.get("KIT_TEST_DB_TEMPLATE") and connection.vendor == "mysql"
    )


def _await_file(path: str | None, seconds: float = 5) -> None:
    """백그라운드 단계가 끝나며 남기는 파일을 기다린다. 끝내 없으면 그냥 간다(느려질 뿐이다)."""
    if not path:
        return
    deadline = time.monotonic() + seconds
    while not Path(path).exists() and time.monotonic() < deadline:
        time.sleep(0.05)  # wait-allow — 다른 프로세스가 만드는 파일은 사건으로 받을 길이 없다


def _no_outside(host: str, port: int) -> list[str]:
    raise OSError(f"시험은 바깥에 나가지 않는다: {host}:{port} — FakeNetwork·FakeHttp 를 넘긴다")


@pytest.fixture(autouse=True, scope="session")
def _offline_transmitters() -> Generator[None]:
    """네트워크를 넘기지 않은 전송기(`Transmitter(network=None)`)는 시험에서 이름을 해석하지 않는다
    — `kit_check --health` 같은 입구가 실제 제공자에 닿지 않게."""
    import functools

    from sandcorp_kit.core.outbound import transport
    from sandcorp_kit.core.outbound.wire import Network

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(transport, "Network", functools.partial(Network, resolver=_no_outside))
        yield


@pytest.fixture(autouse=True)
def _isolated_ext(_kit_testing: None) -> Generator[None]:
    """시험마다 Registry·Slot 을 초기 탐색 완료 상태로 되돌린다(M0.1 `isolated()`)."""
    from sandcorp_kit.core.ext.testing import isolated

    with isolated():
        yield


@pytest.fixture(autouse=True)
def _fresh_purge_ledger() -> Generator[None]:
    """가짜 파기 원장은 모듈 전역이다 — 롤백된 DB 워터마크와 어긋나지 않게 시험마다 비운다."""
    from sandcorp_kit.privacy import ledger_fake

    ledger_fake.LINES.clear()
    yield
    ledger_fake.LINES.clear()


def pytest_generate_tests(metafunc: pytest.Metafunc) -> None:
    """`mcp_entry` 를 받는 시험은 MCP 의 모든 입구(동기·비동기 엔드포인트)로 돈다."""
    if "mcp_entry" in metafunc.fixturenames:
        from tests.mcp_helpers import ENTRIES

        metafunc.parametrize("mcp_entry", ENTRIES)


def pytest_terminal_summary(terminalreporter: Any) -> None:
    if any(flush_stats.values()):
        terminalreporter.write_line(
            f"transactional teardown — 쓴 표만 {flush_stats['fast']} · 전체 flush "
            f"{flush_stats['full'] + flush_stats['fallback']}(그 중 쓴 표만으로 안 되어 돌아간 것 "
            f"{flush_stats['fallback']})"
        )
