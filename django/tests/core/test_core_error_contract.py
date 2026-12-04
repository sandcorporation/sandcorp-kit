"""오류 계약 대조 시험(design.md M0.2 ① 불변식 ②–⑤, spec/modules/core.md 「오류 계약표」).

(a) 키트 오류 클래스마다 계약 행, (b) 직접 응답 자리(`error_response`·`JsonResponse`·
`HttpResponse`)와 래퍼 호출, (c) 동적 code, (d) 계약 행마다 벡터를 대조한다.
"""

from __future__ import annotations

import ast
import importlib
import json
import pkgutil
import re
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pytest
from django.core.checks import Error
from django.core.exceptions import ImproperlyConfigured, PermissionDenied, ValidationError
from django.core.management import CommandError
from django.http import Http404
from django.test import RequestFactory

import sandcorp_kit
from sandcorp_kit.core import checks
from sandcorp_kit.core.errors import (
    BRANCHES,
    Conflict,
    InvalidArgs,
    KitConfigError,
    KitError,
    NeedsHuman,
    NotFound,
    NotPermitted,
    Rejected,
    Transient,
    as_kit_error,
    cli_exit,
    http_answer,
    kit_error_classes,
    qualified_name,
    shared_codes,
    tool_result,
    worker_outcome,
)
from sandcorp_kit.core.ext.registry import Registry
from sandcorp_kit.core.signals import kit_error_answered
from tests.vectors import VECTORS

ROOT = Path(__file__).resolve().parents[3]
SRC = ROOT / "django/src/sandcorp_kit"
CORE_MD = ROOT / "spec/modules/core.md"
NONSTANDARD = {"oauth", "oauth-redirect", "mcp-transport", "probe"}
# 직접 응답을 만드는 이름. `error_response(code, message, status)` 는 위치 인자, 나머지는 `status=`.
DIRECT = {"error_response", "JsonResponse", "HttpResponse"}
# 아직 갈래에 놓지 않은 클래스 — 없다(Y03 에서 비웠다). 새 클래스는 처음부터 갈래 하위로 만든다.
NOT_YET_BRANCHED: set[str] = set()


# --- 계약표 읽기 ---


@dataclass(frozen=True)
class Row:
    boundary: str
    code: str
    status: str
    source: str
    vector: str


@dataclass(frozen=True)
class Contract:
    rows: tuple[Row, ...]
    wrappers: dict[str, frozenset[int]]  # "mcp.http._json" → 허용 상태
    dynamic: frozenset[str]


def _cell(text: str) -> str:
    return text.strip().strip("`")


def _table(section: str, heading: str) -> list[list[str]]:
    """`heading` 절의 첫 표 본문 줄(머리·구분 줄 뺌)."""
    start = section.index(heading)
    lines: list[list[str]] = []
    in_table = False
    for line in section[start:].splitlines()[1:]:
        if line.startswith("|"):
            in_table = True
            lines.append([c.strip() for c in line.strip().strip("|").split("|")])
        elif in_table or line.startswith("#"):
            break
    return lines[2:]


def read_contract(text: str) -> Contract:
    section = text[text.index("## 오류 계약표") :]
    rows = tuple(
        Row(_cell(b), _cell(code), _cell(status), _cell(source), _cell(vector))
        for b, code, status, source, _head, _sec, _extra, vector in _table(section, "### 계약 행")
    )
    wrappers = {
        _cell(name): frozenset(int(s) for s in re.findall(r"\d{3}", statuses))
        for name, statuses in _table(section, "### 래퍼")
    }
    dynamic = frozenset(_cell(r[0]) for r in _table(section, "### 동적 code"))
    return Contract(rows, wrappers, dynamic)


CONTRACT = read_contract(CORE_MD.read_text(encoding="utf-8"))


# --- 직접 응답 검사(AST) ---


def _literal_statuses(node: ast.expr) -> list[int] | None:
    """상태 식이 리터럴(또는 리터럴끼리의 조건식)이면 그 값들, 아니면 None."""
    if isinstance(node, ast.Constant) and isinstance(node.value, int):
        return [node.value]
    if isinstance(node, ast.IfExp):
        body, orelse = _literal_statuses(node.body), _literal_statuses(node.orelse)
        return None if body is None or orelse is None else body + orelse
    return None


def _call_name(node: ast.Call) -> str | None:
    if isinstance(node.func, ast.Name):
        return node.func.id
    if isinstance(node.func, ast.Attribute):
        return node.func.attr
    return None


def _status_arg(node: ast.Call, name: str, position: int) -> ast.expr | None:
    for keyword in node.keywords:
        if keyword.arg == "status":
            return keyword.value
    if name == "error_response" or name not in DIRECT:
        return node.args[position] if len(node.args) > position else None
    return None


def _code_of(node: ast.Call, name: str) -> str | None:
    """오류 code 리터럴 — `error_response` 첫 인자, 또는 본문 사전 리터럴의 `"error"`."""
    first = node.args[0] if node.args else None
    if name == "error_response":
        if isinstance(first, ast.Constant) and isinstance(first.value, str):
            return first.value
        return ""
    if isinstance(first, ast.Dict):
        for key, value in zip(first.keys, first.values, strict=True):
            if isinstance(key, ast.Constant) and key.value == "error":
                if isinstance(value, ast.Constant) and isinstance(value.value, str):
                    return value.value
                return ""
    return None


class _Scanner(ast.NodeVisitor):
    def __init__(self, module: str, path: str, contract: Contract) -> None:
        self.module, self.path, self.contract = module, path, contract
        self.problems: list[str] = []
        self.function: list[str] = []
        self.local: set[str] = set()
        self.status_at: dict[str, int] = {}  # 래퍼 이름 → `status` 인자 자리
        self.kit_classes = {cls.__name__ for cls in kit_error_classes()}

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self.function.append(node.name)
        self.generic_visit(node)
        self.function.pop()

    def visit_Call(self, node: ast.Call) -> None:
        name = _call_name(node)
        if name is not None:
            self._direct(node, name)
            self._dynamic(node, name)
        self.generic_visit(node)

    def _bad(self, node: ast.Call, message: str) -> None:
        self.problems.append(f"{self.path}:{node.lineno}: {message}")

    def _wrapper(self, name: str) -> str | None:
        """이름이 같은 등록 래퍼 — 이 모듈의 것을 먼저. 모듈이 같은 이름의 다른 함수를 정의했으면
        그 함수(래퍼가 아님)다."""
        own = f"{self.module}.{name}"
        if own in self.contract.wrappers:
            return own
        if name in self.local:
            return None
        return next((w for w in self.contract.wrappers if w.rsplit(".", 1)[1] == name), None)

    def _direct(self, node: ast.Call, name: str) -> None:
        wrapper = self._wrapper(name) if name not in DIRECT else None
        if name not in DIRECT and wrapper is None:
            return
        if wrapper is not None:
            home = wrapper.rsplit(".", 1)[0]
            if home != self.module:
                self._bad(node, f"래퍼 {wrapper} 를 정의한 모듈 밖에서 부른다")
                return
        inside = self.function[-1] if self.function else ""
        if f"{self.module}.{inside}" in self.contract.wrappers and name in DIRECT:
            return  # 등록한 래퍼의 몸 — 상태 인자를 그대로 넘긴다
        expr = _status_arg(
            node, name, 2 if name == "error_response" else self.status_at.get(name, 1)
        )
        statuses = [200] if expr is None else _literal_statuses(expr)
        if statuses is None:
            self._bad(node, f"응답 상태가 리터럴이 아니다({name})")
            return
        if wrapper is not None:
            allowed = self.contract.wrappers[wrapper]
            for status in statuses:
                if status not in allowed:
                    self._bad(node, f"래퍼 {wrapper} 상태 {status} 가 등록 밖이다")
        source = f"래퍼: {wrapper}" if wrapper else f"직접: {self.path}"
        for status in statuses:
            if status >= 400:
                self._row(node, source, _code_of(node, name), status)

    def _row(self, node: ast.Call, source: str, code: str | None, status: int) -> None:
        if code == "":
            self._bad(node, "오류 code 가 리터럴이 아니다")
            return
        for row in self.contract.rows:
            if row.source != source or row.status != str(status):
                continue
            if code is None and row.boundary in NONSTANDARD:
                return
            if code is not None and row.code == code:
                return
        self._bad(node, f"계약표 밖 직접 응답 ({source}, {code}, {status})")

    def _dynamic(self, node: ast.Call, name: str) -> None:
        if name not in self.kit_classes:
            return
        code = next((k.value for k in node.keywords if k.arg == "code"), None)
        if code is None:
            return
        if not (isinstance(code, ast.Constant) and isinstance(code.value, str)):
            self._bad(node, f"동적 code 가 리터럴이 아니다({name})")
        elif code.value not in self.contract.dynamic:
            self._bad(node, f"계약표 「동적 code」 밖 code {code.value!r}")


def scan(module: str, path: str, source: str, contract: Contract = CONTRACT) -> list[str]:
    scanner = _Scanner(module, path, contract)
    tree = ast.parse(source)
    functions = [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)]
    scanner.local = {f.name for f in functions}
    scanner.status_at = {
        f.name: [a.arg for a in f.args.args].index("status")
        for f in functions
        if "status" in [a.arg for a in f.args.args]
    }
    scanner.visit(tree)
    return scanner.problems


def _kit_sources() -> list[tuple[str, str, Path]]:
    found = []
    for file in sorted(SRC.rglob("*.py")):
        relative = file.relative_to(SRC)
        if "migrations" in relative.parts or relative == Path("core/errors.py"):
            continue  # errors.py 는 오류 형식을 만드는 자리(`KitError.response`·`error_response`)
        module = ".".join(relative.with_suffix("").parts)
        found.append((module, relative.as_posix(), file))
    return found


def _import_all() -> None:
    for info in pkgutil.walk_packages(sandcorp_kit.__path__, "sandcorp_kit."):
        if ".migrations" not in info.name:
            importlib.import_module(info.name)


def _kit_classes() -> list[type[KitError]]:
    _import_all()
    return [c for c in kit_error_classes() if c.__module__.startswith("sandcorp_kit.")]


def _short(cls: type) -> str:
    return qualified_name(cls).removeprefix("sandcorp_kit.")


# --- (a) 클래스 ---


def test_every_kit_error_class_has_its_http_row() -> None:
    missing = []
    for cls in _kit_classes():
        rows = [r for r in CONTRACT.rows if r.source == _short(cls)]
        if not any(r.code in (cls.code, "*") and r.status == str(cls.status) for r in rows):
            missing.append(f"{_short(cls)} ({cls.code}, {cls.status})")
    assert missing == []


def test_every_contract_class_exists() -> None:
    names = {_short(cls) for cls in _kit_classes()}
    pattern = re.compile(r"[a-z_]+\.[a-z_]+\.[A-Za-z]+")
    sources = {r.source for r in CONTRACT.rows if pattern.fullmatch(r.source)}
    assert sources - names == set()


def test_kit_errors_sit_under_exactly_one_branch() -> None:
    wrong = []
    for cls in _kit_classes():
        under = [b for b in BRANCHES if issubclass(cls, b)]
        if cls in BRANCHES:
            continue
        if _short(cls) in NOT_YET_BRANCHED:
            if under:
                wrong.append(f"{_short(cls)}: 갈래에 놓였으니 NOT_YET_BRANCHED 에서 뺀다")
        elif len(under) != 1:
            wrong.append(f"{_short(cls)}: 갈래 {len(under)}개")
    assert wrong == []


def _related(first: str, second: str) -> bool:
    """한 클래스가 다른 클래스의 하위인가 — 「한 클래스(와 그 하위)」."""
    classes = {_short(cls): cls for cls in _kit_classes()}
    a, b = classes.get(first), classes.get(second)
    return a is not None and b is not None and (issubclass(a, b) or issubclass(b, a))


def test_code_status_pair_belongs_to_one_class_per_boundary() -> None:
    seen: dict[tuple[str, str, str], str] = {}
    clash = []
    for row in CONTRACT.rows:
        if row.code in ("-", "*"):
            continue
        key = (row.boundary, row.code, row.status)
        if key in seen and seen[key] != row.source and not _related(seen[key], row.source):
            clash.append(f"{key}: {seen[key]} / {row.source}")
        seen.setdefault(key, row.source)
    assert clash == []


# --- 시작 검사: code 공유 ---


def test_current_kit_classes_share_no_code_outside_allowed_pair() -> None:
    _import_all()
    assert checks.check_error_codes() == []


def test_shared_code_outside_pair_is_startup_error() -> None:
    class First(Rejected):
        code = "dup_code"

    class Second(Conflict):
        code = "dup_code"

    try:
        found = shared_codes([First, Second])
        assert list(found) == ["dup_code"]
        messages = checks.check_error_codes()
        assert [m.id for m in messages] == ["kit_core.E101"]
        assert isinstance(messages[0], Error)
    finally:
        del First, Second
        import gc

        gc.collect()


def test_inherited_code_is_not_a_declaration() -> None:
    class Child(NotFound):
        pass

    assert shared_codes([NotFound, Child]) == {}


# --- (b) 직접 응답·래퍼, (c) 동적 code ---


def test_kit_code_matches_contract() -> None:
    problems = []
    for module, path, file in _kit_sources():
        problems += scan(module, path, file.read_text(encoding="utf-8"))
    assert problems == []


@pytest.mark.parametrize(
    ("module", "source", "expected"),
    [
        pytest.param(
            "notify.webhooks",
            'error_response("brand_new", "x", 400)',
            "계약표 밖 직접 응답",
            id="direct_response_outside_contract",
        ),
        pytest.param(
            "notify.webhooks",
            "error_response(code, 'x', 400)",
            "리터럴이 아니다",
            id="direct_response_variable_code",
        ),
        pytest.param(
            "core.views",
            "JsonResponse({'status': 'x'}, status=status)",
            "리터럴이 아니다",
            id="direct_response_variable_status",
        ),
        pytest.param(
            "ai.http",
            "_json({'a': 1}, 400)",
            "정의한 모듈 밖",
            id="wrapper_called_outside_its_module",
        ),
        pytest.param(
            "mcp.http",
            "def f(s):\n    return _json({}, s)",
            "리터럴이 아니다",
            id="wrapper_variable_status",
        ),
        pytest.param(
            "mcp.http",
            "_json({}, 409)",
            "등록 밖",
            id="wrapper_status_outside_set",
        ),
        pytest.param(
            "ai.http",
            "def reply(data, status):\n    return JsonResponse(data, status=status)",
            "리터럴이 아니다",
            id="unregistered_wrapper",
        ),
        pytest.param(
            "ai.service",
            "Rejected('x', code=name)",
            "동적 code 가 리터럴이 아니다",
            id="dynamic_code_variable",
        ),
        pytest.param(
            "ai.service",
            "Rejected('x', code='never_declared')",
            "「동적 code」 밖",
            id="dynamic_code_outside_contract",
        ),
    ],
)
def test_scanner_catches(module: str, source: str, expected: str) -> None:
    problems = scan(module, module.replace(".", "/") + ".py", source)
    assert any(expected in p for p in problems), problems


def test_scanner_passes_registered_shapes() -> None:
    ok = [
        ("mcp.http", 'error_response("origin_forbidden", "x", 403)'),
        ("mcp.http", "_json({}, 400)"),
        ("mcp.http", "def _json(body, status=200):\n    return JsonResponse(body, status=status)"),
        ("core.views", "JsonResponse({'status': 'x'}, status=200 if ok else 503)"),
        ("perm.http", "JsonResponse({'a': 1})"),
    ]
    for module, source in ok:
        assert scan(module, module.replace(".", "/") + ".py", source) == [], source


# --- (d) 벡터 ---


def test_every_contract_row_has_a_vector() -> None:
    missing = []
    for row in CONTRACT.rows:
        file, _, case = row.vector.partition("#")
        path = VECTORS / file
        if not path.exists():
            missing.append(row.vector)
            continue
        names = {c["name"] for c in json.loads(path.read_text(encoding="utf-8"))["cases"]}
        if case not in names:
            missing.append(row.vector)
    assert missing == []


def test_contract_reader_catches_missing_vector() -> None:
    text = CORE_MD.read_text(encoding="utf-8").replace(
        "core/compat/errors/http.json#core_errors_NotFound", "core/compat/errors/http.json#gone"
    )
    rows = read_contract(text).rows
    assert any(r.vector.endswith("#gone") for r in rows)


# --- 변환 함수 ---


def test_as_kit_error() -> None:
    kit = NotFound("x")
    assert as_kit_error(kit) is kit
    invalid = as_kit_error(ValidationError({"title": ValidationError("빈칸", code="required")}))
    assert isinstance(invalid, InvalidArgs)
    assert (invalid.code, invalid.fields) == ("invalid_args", {"title": ["required"]})
    assert as_kit_error(ValidationError("전체")).fields == {"__all__": ["invalid"]}  # type: ignore[union-attr]
    assert isinstance(as_kit_error(PermissionDenied("x")), NotPermitted)
    assert isinstance(as_kit_error(Http404("x")), NotFound)
    assert as_kit_error(RuntimeError("bug")) is None
    assert as_kit_error(ImproperlyConfigured("x")) is None


def test_http_answer_headers_and_signal() -> None:
    sent: list[KitError] = []

    def receiver(sender: object, error: KitError, **kwargs: object) -> None:
        sent.append(error)

    kit_error_answered.connect(receiver, weak=False)
    try:
        error = Transient("잠시 뒤", retry_after=5)
        response = http_answer(RequestFactory().get("/"), error)
        plain = http_answer(RequestFactory().get("/"), Transient("잠시 뒤"))
    finally:
        kit_error_answered.disconnect(receiver)
    assert (response.status_code, response["Retry-After"]) == (503, "5")
    assert "Retry-After" not in plain
    assert sent[0] is error


def test_tool_result_shape_and_audit() -> None:
    failure = tool_result(Rejected.at("size", "too_big", "크다"))
    assert failure.result["isError"] is True
    assert failure.result["structuredContent"] == {
        "error": "too_big",
        "message": "크다",
        "fields": {"size": ["too_big"]},
    }
    assert (failure.audit, failure.code) == ("tool_error", "too_big")
    assert tool_result(NotPermitted("x")).audit == "denied"


@pytest.mark.parametrize(
    ("error", "phase", "action", "alert", "security"),
    [
        (RuntimeError("bug"), "send", "retry", False, False),
        (Transient("x"), "send", "retry", False, False),
        (Rejected("x"), "send", "fail", False, False),
        (NotFound("x"), "run", "fail", False, False),
        (Conflict("x"), "send", "fail", False, False),
        (NotPermitted("x"), "run", "fail", False, True),
        (NeedsHuman("x"), "send", "unknown", True, False),
        (NeedsHuman("x"), "run", "fail", True, False),
        (KitConfigError("x"), "send", "fail", True, False),
        (ImproperlyConfigured("x"), "run", "fail", True, False),
        (InvalidArgs("x"), "send", "fail", False, False),  # Rejected 하위(C1)
    ],
)
def test_worker_outcome_table(
    error: BaseException, phase: str, action: str, alert: bool, security: bool
) -> None:
    outcome = worker_outcome(error, phase=phase)  # type: ignore[arg-type]
    assert (outcome.action, outcome.alert, outcome.security) == (action, alert, security)


def test_worker_outcome_text_and_lookup_phase_refused() -> None:
    # run 단계 NeedsHuman 은 needs_human:<code>. send 단계는 지금 Outbox 행에 남던 글 그대로 —
    # 옛 Retry·GiveUp·Uncertain 자리(갈래 클래스 자체)는 메시지만, 그 밖은 `클래스: 메시지`.
    assert worker_outcome(NeedsHuman("x", code="sent_maybe"), phase="run").error == (
        "needs_human:sent_maybe"
    )
    assert worker_outcome(NeedsHuman("응답 없음"), phase="send").error == "응답 없음"
    assert worker_outcome(Transient("일시"), phase="send").error == "일시"
    assert worker_outcome(Transient("일시"), phase="run").error == "Transient: 일시"
    assert worker_outcome(NotFound("없음"), phase="send").error == "NotFound: 없음"
    with pytest.raises(ValueError, match="phase"):
        worker_outcome(RuntimeError(), phase="lookup")  # type: ignore[arg-type]


def test_cli_exit() -> None:
    kit = cli_exit(Conflict("이미 바뀌었다"))
    config = cli_exit(KitConfigError("SLOT 없음"))
    assert isinstance(kit, CommandError) and isinstance(config, CommandError)
    assert (str(kit), kit.returncode) == ("conflict: 이미 바뀌었다", 1)
    assert (str(config), config.returncode) == ("설정 오류(KitConfigError): SLOT 없음", 1)


def test_error_code_check_skips_modules_of_missing_extras(monkeypatch: pytest.MonkeyPatch) -> None:
    """mcp 만 깔고 auth extras 가 없을 때도 E101 검사가 넘어간다(extras mcp CI)."""
    real = importlib.import_module

    def fake(name: str, package: str | None = None) -> object:
        if name == "sandcorp_kit.mcp.http":
            raise ModuleNotFoundError("No module named 'authlib'", name="authlib")
        return real(name, package)

    monkeypatch.setattr(importlib, "import_module", fake)
    checks._import_kit_modules()


def test_error_code_check_walks_the_disk_once_per_package() -> None:
    """모듈 이름 목록은 패키지마다 한 번만 만든다 — 두 번째 점검은 캐시에서 읽는다(#227)."""
    checks._import_kit_modules()
    before = checks._module_names.cache_info()
    checks._import_kit_modules()
    after = checks._module_names.cache_info()
    assert after.misses == before.misses and after.hits > before.hits


def _module_imports(monkeypatch: pytest.MonkeyPatch, body: Callable[[], object]) -> None:
    """설치된 키트 앱 모듈 `sandcorp_kit.mcp.http` 의 import 를 `body()` 로 바꾼다."""
    real = importlib.import_module

    def fake(name: str, package: str | None = None) -> object:
        if name == "sandcorp_kit.mcp.http":
            return body()
        return real(name, package)

    monkeypatch.setattr(importlib, "import_module", fake)


def test_error_code_check_reports_late_registration_of_installed_app(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """설치된 앱의 모듈이 봉인 뒤 기존 등록부에 등록 — 건너뛰지 않고 E102(오류 code 도 못 본다)."""
    real = importlib.import_module
    _module_imports(monkeypatch, lambda: real("tests.late_job"))
    try:
        messages = checks.check_error_codes()
    finally:
        sys.modules.pop("tests.late_job", None)
    assert [m.id for m in messages] == ["kit_core.E102"]
    assert "sandcorp_kit.mcp.http" in messages[0].msg and "jobs.jobs" in messages[0].msg


def test_error_code_check_skips_registry_of_uninstalled_app(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """설치하지 않은 앱의 등록부를 처음 만드는 모듈(jobs 없이 `mcp.jobs`)만 건너뛴다."""
    _module_imports(monkeypatch, lambda: Registry("absent.things"))
    assert checks.check_error_codes() == []


def test_error_code_check_raises_on_missing_kit_module(monkeypatch: pytest.MonkeyPatch) -> None:
    real = importlib.import_module

    def fake(name: str, package: str | None = None) -> object:
        if name == "sandcorp_kit.mcp.http":
            raise ModuleNotFoundError("gone", name="sandcorp_kit.mcp.gone")
        return real(name, package)

    monkeypatch.setattr(importlib, "import_module", fake)
    with pytest.raises(ModuleNotFoundError):
        checks._import_kit_modules()
