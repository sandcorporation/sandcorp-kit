"""상태 쓰기 정적 검사기(M0.2 ②, spec/modules/core.md 「상태 쓰기 검사」).

    python tools/check_transitions.py [--moves <파일>] [--list] <경로>...

전이표 대상 모델의 **보호 열**(상태 열)에 닿을 수 있는 쓰기를 기본 거부한다. 대상은 검사하는
파일의 `StateMachine(<모델>, field=…)` 선언과 `core/transitions.py` 의 `UNMOVED`(아직 전이표로
옮기지 않은 모델 — 옮길 때마다 빠진다)다. 대상 모델을 이름으로 import 하거나 import 한 모듈의
속성으로 닿거나(`models.Outbox`) `get_model` 을 부르는 모듈과 그 모델의 앱 모듈 전부를 본다.

  S000  표지 잘못 — 까닭 없음·`not-target` 에 대상 모델이나 모르는 모델을 적음.
  S001  QuerySet 쓰기 — `update`(위치 인자·`QuerySet.update(qs, …)` 포함)·`scoped_update`·
        `scoped_bulk_*`(import 별칭·모듈 속성·지역 대입 포함)·`_update`·`create`(initial 밖)·
        `get_or_create`/`update_or_create`(`defaults` 포함)·`bulk_update`·`bulk_create`.
  S002  속성 쓰기 — `obj.<보호 열> = …`·`setattr(obj, <이름>, …)`.
  S003  `save()` — 보호 열을 뺀 `update_fields` 리터럴만 통과(없거나 변수면 거부). 대상 모델의
        위치 인자 `save(x)`·`<Model>.save(obj)` 도. `save(force_insert=True)` 는 그 앞에서 같은
        함수가 **그 모델의 전이표**로 **그 객체**에 `check_initial(<상태>, <객체>)`(또는
        `check_initial(<객체>.<상태 열>)`)을 불렀을 때만 통과(새 행).
  S004  우회 — `raw()`·`extra()`·`cursor()`·`RawSQL`.
  S005  관리 화면 — 대상 모델의 `ModelAdmin` 이 보호 열을 `readonly_fields` 에 두지 않음.
        열 전부가 보호 열(`*`)인 모델은 `ReadOnlyAdmin` 을 바탕으로 하지 않음.
  S006  신뢰된 쓰기 진입점 — `trusted_entry()` 를 `management/commands/`·`migrations/` 밖에서,
        `migrate_values()` 를 `migrations/` 밖에서 부름(운영 설정 쓰기 행렬의 `system` 줄).

운영 설정 두 모델은 `core/ops.py` 의 `GUARDED`(`{"<앱>.<모델>": "*"}`)로 대상이 된다 — 열 전부가
보호 열이라 어떤 쓰기든 잡는다(허용 자리 `core/ops.py` 와 마이그레이션 표지만 쓴다).

receiver(쓰는 쪽) 판정: `<Model>.objects`·`_default_manager` 사슬, 한 번 대입한 지역 별칭,
반환 주석이 `QuerySet[<Model>]`·`<Model>` 인 함수의 호출, `<Model>(…)` 생성, `get/first/…`
결과, `for x in <QuerySet>`, 타입 주석. 다른 모델로 해석되면 통과하고, 해석하지 못해도 보호 열에
닿지 않음이 리터럴로 보이면 통과한다. 고치는 길은 타입 주석을 더하거나 줄 끝에
`# transitions: not-target <Model> — <까닭>` 을 다는 것이다.

허용 자리: `core/transitions.py`·`core/ops.py`·`core/scoped.py`(범용 쓰기 도구 — 호출자를 본다),
`core/db_testing.py`(시험 뒤처리), 시험(`tests` 폴더·`test_*.py`). 마이그레이션은 파일에
`# transitions: migration — <까닭>` 이 있을 때만. 지금 코드에 남은 자리는 「옮길 자리」 목록
(`--moves`, 기본 `tools/check_transitions_moves.txt`)에 적고, 목록 밖 위반과 이미 사라진 목록 줄을 모두
실패로 본다. `--list` 는 지금 위반을 목록 줄 꼴로 찍는다.
"""

from __future__ import annotations

import ast
import gc
import re
import sys
from collections import Counter
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path

MOVES = Path(__file__).with_name("check_transitions_moves.txt")
ALL_COLUMNS = "*"
_TARGET_TABLES = frozenset({"UNMOVED", "GUARDED"})
# 신뢰된 쓰기 진입점 — 이름 → 부를 수 있는 폴더.
_TRUSTED_CALLS = {
    "trusted_entry": frozenset({"commands", "migrations"}),
    "migrate_values": frozenset({"migrations"}),
}
# `core/scoped.py` 는 FK 를 검사하는 범용 쓰기 도구다 — 호출자를 `scoped_*` 규칙으로 본다.
# 이름 붙은 DB 잠금 SQL(`SELECT pg_try_advisory_lock` 등)만 쓰는 파일 — 상태 열을 쓰지 않는다.
# `core/db_testing.py` 는 시험 뒤처리다(세고 표를 통째로 지운다) — 운영 코드는 import 하지 않는다.
_ALLOWED_FILES = (
    ("core", "transitions.py"),
    ("core", "ops.py"),
    ("core", "scoped.py"),
    ("state", "db_lock.py"),
    ("core", "db_testing.py"),
)
_MODEL_BASES = frozenset({"Model", "TenantScoped"})
_MARK = re.compile(r"#\s*transitions:\s*(?P<kind>[\w-]+)(?P<rest>.*)$")
_REASON = re.compile(r"[—-]\s*\S")
_MANAGERS = frozenset({"objects", "_default_manager", "_base_manager"})
_QS_METHODS = frozenset(
    {
        "all",
        "filter",
        "exclude",
        "select_for_update",
        "select_related",
        "prefetch_related",
        "order_by",
        "using",
        "only",
        "defer",
        "distinct",
        "annotate",
        "alias",
        "none",
        "reverse",
        "unscoped",
        "iterator",
    }
)
_INST_METHODS = frozenset({"get", "first", "last", "earliest", "latest", "create"})
_PAIR_METHODS = frozenset({"get_or_create", "update_or_create"})
_INST_FUNCS = frozenset({"get_scoped", "get_object_or_404"})
_SCOPED_WRITES = frozenset({"scoped_update", "scoped_bulk_update", "scoped_bulk_create"})
_QS_CLASSES = frozenset({"QuerySet", "Manager", "BaseManager"})
# 무엇이든 될 수 있는 주석 — 해석 불가로 둔다.
_OPAQUE = frozenset({"Any", "object", "Model", "TenantScoped", "Self"})

# 해석 결과 — ("cls"|"qs"|"inst"|"pair", 모델 이름) 또는 ("obj", 클래스 이름: 모델이 아닌 것).
Res = tuple[str, str] | None


@dataclass(frozen=True, order=True)
class Violation:
    path: str
    line: int
    rule: str
    message: str
    scope: str = "<module>"
    model: str = "?"
    end: int = field(default=0, compare=False)

    def __str__(self) -> str:
        return f"{self.path}:{self.line}: {self.rule} {self.message}"

    @property
    def key(self) -> str:
        """「옮길 자리」 목록 줄 — 줄 번호 없이 자리(파일·함수)·규칙·모델."""
        return f"{self.path} {self.scope} {self.rule} {self.model}"


@dataclass
class Index:
    """검사하는 파일 전부에서 모은 모델·대상·함수 반환 주석."""

    models: dict[str, Path] = field(default_factory=dict)  # 모델 이름 → 선언 파일
    targets: dict[str, frozenset[str]] = field(default_factory=dict)  # 대상 → 보호 열
    initial: dict[str, frozenset[str]] = field(default_factory=dict)  # 대상 → initial 상태
    machines: dict[str, str] = field(default_factory=dict)  # 전이표 변수 이름 → 모델
    # 파일 → 함수 이름 → 반환 주석. 같은 파일 것을 먼저, 없으면 import 한 이름을 다른 파일에서.
    returns: dict[Path, dict[str, ast.expr]] = field(default_factory=dict)

    def returns_of(self, path: Path, name: str, imported: set[str]) -> ast.expr | None:
        own = self.returns.get(path, {})
        if name in own:
            return own[name]
        if name not in imported:
            return None
        for other in self.returns.values():
            if name in other:
                return other[name]
        return None

    @property
    def protected(self) -> frozenset[str]:
        """해석하지 못한 receiver 에 견줄 열 — `*`(열 전부) 대상은 해석된 receiver 로만 잡는다."""
        found: frozenset[str] = (
            frozenset().union(*self.targets.values()) if self.targets else frozenset()
        )
        return found - {ALL_COLUMNS}


_WALKED: dict[int, tuple[ast.Module, dict[type, list[ast.AST]]]] = {}
_IMPORTS = (ast.Import, ast.ImportFrom)


def _children(node: ast.AST) -> list[ast.AST]:
    """`ast.iter_child_nodes` 와 같은 자식 목록(차례 포함) — 필드 이름 짝짓기를 건너뛴 판."""
    out: list[ast.AST] = []
    for name in node._fields:
        value = getattr(node, name, None)
        if isinstance(value, ast.AST):
            out.append(value)
        elif isinstance(value, list):
            out.extend(item for item in value if isinstance(item, ast.AST))
    return out


def _nodes(tree: ast.Module, *types: type) -> list[ast.AST]:
    """파일 하나의 노드 중 `types` 인 것(차례 유지) — 여러 규칙이 같은 트리를 다시 훑지 않게
    한 번만 모아 종류별로 나눠 둔다."""
    found = _WALKED.get(id(tree))
    if found is None or found[0] is not tree:
        by_type: dict[type, list[ast.AST]] = {}
        # `ast.walk` 와 같은 너비 우선 차례 — 자식 목록을 남겨 `_scope_nodes` 가 다시 만들지 않는다.
        queue: list[ast.AST] = [tree]
        for i, node in enumerate(queue):
            node._kit_order = i  # type: ignore[attr-defined]
            by_type.setdefault(type(node), []).append(node)
            children = _children(node)
            node._kit_children = children  # type: ignore[attr-defined]
            queue.extend(children)
        found = (tree, by_type)
        _WALKED[id(tree)] = found
    lists = [found[1].get(t, []) for t in types]
    if len(lists) == 1:
        return lists[0]
    return sorted((n for nodes in lists for n in nodes), key=lambda n: n._kit_order)  # type: ignore[attr-defined]


def python_files(paths: Iterable[Path]) -> Iterator[Path]:
    for root in paths:
        files = [root] if root.is_file() else sorted(root.rglob("*.py"))
        for path in files:
            parts = path.relative_to(root).parts if root.is_dir() else (path.name,)
            if "tests" in parts or path.name.startswith("test_"):
                continue
            yield path


def _name(node: ast.expr) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    if isinstance(node, ast.Subscript):
        return _name(node.value)
    return None


def _strings(node: ast.expr | None) -> list[str] | None:
    """리터럴 문자열 목록·튜플·집합이면 그 값, 아니면 None."""
    if not isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        return None
    values = [e.value for e in node.elts if isinstance(e, ast.Constant)]
    strings = [v for v in values if isinstance(v, str)]
    return strings if len(strings) == len(node.elts) else None


def _app_dir(path: Path) -> Path:
    """모델 선언 파일의 앱 폴더 — `app/models.py` 또는 `app/models/<x>.py`."""
    return path.parent.parent if path.parent.name == "models" else path.parent


def build_index(trees: dict[Path, ast.Module]) -> Index:
    index = Index()
    bases: dict[str, set[str]] = {}
    where: dict[str, Path] = {}
    for path, tree in trees.items():
        for node in _nodes(tree, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef):
            if isinstance(node, ast.ClassDef):
                bases.setdefault(node.name, set()).update(
                    n for n in (_name(b) for b in node.bases) if n
                )
                where.setdefault(node.name, path)
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.returns:
                index.returns.setdefault(path, {}).setdefault(node.name, node.returns)
    found = set(_MODEL_BASES)
    grew = True
    while grew:
        grew = False
        for name, parents in bases.items():
            if name not in found and parents & found:
                found.add(name)
                grew = True
    index.models = {n: where[n] for n in found if n in where and n not in _MODEL_BASES}
    for tree in trees.values():
        aliases = _import_aliases(tree)
        for node in _nodes(tree, ast.Assign, ast.AnnAssign, ast.Call):
            _collect_unmoved(node, index)
            if isinstance(node, ast.Call) and _name(node.func) == "StateMachine" and node.args:
                model = _name(node.args[0])
                model = aliases.get(model or "", model)
                if model is None:
                    continue
                kw = {k.arg: k.value for k in node.keywords if k.arg}
                fld = kw.get("field")
                column = fld.value if isinstance(fld, ast.Constant) else "status"
                index.targets[model] = frozenset({str(column)})
                for holder in _assigned_to(tree, node):
                    index.machines[holder] = model
                init = kw.get("initial")
                index.initial[model] = frozenset(
                    _strings(init) or (_dict_keys(init) if isinstance(init, ast.Dict) else [])
                )
    return index


def _assigned_to(tree: ast.Module, call: ast.Call) -> list[str]:
    """`NAME = <call>`·`NAME: T = <call>` 의 이름들."""
    for node in _nodes(tree, ast.Assign, ast.AnnAssign):
        if isinstance(node, ast.Assign) and node.value is call:
            return [t.id for t in node.targets if isinstance(t, ast.Name)]
        if (
            isinstance(node, ast.AnnAssign)
            and node.value is call
            and isinstance(node.target, ast.Name)
        ):
            return [node.target.id]
    return []


def _module_names(tree: ast.Module) -> set[str]:
    """import 로 묶인 이름 — `from a import models`·`import a.models as m`·`import a`."""
    found: set[str] = set()
    for node in _nodes(tree, *_IMPORTS):
        if isinstance(node, ast.Import):
            found.update(alias.asname or alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            found.update(alias.asname or alias.name for alias in node.names)
    return found


def _dict_keys(node: ast.Dict) -> list[str]:
    return [k.value for k in node.keys if isinstance(k, ast.Constant) and isinstance(k.value, str)]


def _collect_unmoved(node: ast.AST, index: Index) -> None:
    """`UNMOVED = {"<앱 라벨>.<모델>": "<열>", …}`(아직 옮기지 않은 대상)·`GUARDED`(운영 설정)."""
    target: ast.expr | None = None
    value: ast.expr | None = None
    if isinstance(node, ast.Assign) and len(node.targets) == 1:
        target, value = node.targets[0], node.value
    elif isinstance(node, ast.AnnAssign):
        target, value = node.target, node.value
    if not (isinstance(target, ast.Name) and target.id in _TARGET_TABLES):
        return
    if not isinstance(value, ast.Dict):
        return
    for k, v in zip(value.keys, value.values, strict=True):
        if isinstance(k, ast.Constant) and isinstance(v, ast.Constant):
            model = str(k.value).rsplit(".", 1)[-1]
            index.targets.setdefault(model, frozenset({str(v.value)}))


def _import_aliases(tree: ast.Module) -> dict[str, str]:
    """`from x import A as B` → {B: A}."""
    return {
        alias.asname: alias.name
        for node in _nodes(tree, ast.ImportFrom)
        if isinstance(node, ast.ImportFrom)
        for alias in node.names
        if alias.asname
    }


def _imported_names(tree: ast.Module) -> set[str]:
    return {
        alias.name
        for node in _nodes(tree, ast.ImportFrom)
        if isinstance(node, ast.ImportFrom)
        for alias in node.names
    }


@dataclass
class _Binding:
    line: int
    top: bool  # 함수 몸통 바로 아래 문장(분기 안이 아님)
    value: ast.expr | None  # 대입 값(없으면 kind·model 이 이미 정해짐)
    res: Res = None
    unpack: int | None = None  # 튜플 풀기에서의 자리


def _is_true(node: ast.expr | None) -> bool:
    return isinstance(node, ast.Constant) and node.value is True


class _Scope:
    """함수(또는 모듈) 하나의 지역 이름 출처."""

    def __init__(
        self,
        checker: _Module,
        node: ast.AST,
        qualname: str,
        self_res: Res,
        parent: _Scope | None,
    ) -> None:
        self.checker = checker
        self.node = node
        self.qualname = qualname
        self.parent = parent
        self.bindings: dict[str, list[_Binding]] = {}
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            args = [*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs]
            for i, arg in enumerate(args):
                res = self_res if i == 0 and self_res and arg.arg in ("self", "cls") else None
                if arg.annotation is not None:
                    res = checker.from_annotation(arg.annotation)
                self.bindings[arg.arg] = [_Binding(0, True, None, res)]
            body = node.body
        else:
            body = node.body if isinstance(node, ast.Module) else []
        self._collect(body, top=True)

    def _bind(self, name: str, binding: _Binding) -> None:
        self.bindings.setdefault(name, []).append(binding)

    def _collect(self, body: list[ast.stmt], *, top: bool) -> None:
        for stmt in body:
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            if isinstance(stmt, ast.Assign):
                for target in stmt.targets:
                    self._bind_target(target, stmt.value, stmt.lineno, top)
            elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
                res = self.checker.from_annotation(stmt.annotation)
                self._bind(stmt.target.id, _Binding(stmt.lineno, top, None, res))
            elif isinstance(stmt, (ast.For, ast.AsyncFor)) and isinstance(stmt.target, ast.Name):
                self._bind(stmt.target.id, _Binding(stmt.lineno, False, stmt.iter, None, -1))
            elif isinstance(stmt, (ast.With, ast.AsyncWith)):
                for item in stmt.items:
                    if isinstance(item.optional_vars, ast.Name):
                        self._bind(item.optional_vars.id, _Binding(stmt.lineno, top, None, None))
            for child in ("body", "orelse", "finalbody"):
                nested = getattr(stmt, child, None)
                if isinstance(nested, list):
                    self._collect(nested, top=top and isinstance(stmt, (ast.With, ast.AsyncWith)))
            for handler in getattr(stmt, "handlers", []):
                self._collect(handler.body, top=False)
            for case in getattr(stmt, "cases", []):
                self._collect(case.body, top=False)

    def _bind_target(self, target: ast.expr, value: ast.expr, line: int, top: bool) -> None:
        if isinstance(target, ast.Name):
            self._bind(target.id, _Binding(line, top, value))
        elif isinstance(target, ast.Tuple):
            for i, elt in enumerate(target.elts):
                if isinstance(elt, ast.Name):
                    self._bind(elt.id, _Binding(line, top, value, None, i))

    def lookup(self, name: str, line: int, depth: int) -> Res:
        found = [b for b in self.bindings.get(name, []) if b.line < line]
        if not found:
            if name in self.bindings:  # 쓰기 뒤에서만 대입된 이름
                return None
            return self.parent.lookup(name, 10**9, depth) if self.parent else None
        results = [self._binding_res(b, depth) for b in found]
        if all(r == results[0] for r in results):
            return results[0]
        last = max(found, key=lambda b: b.line)
        return self._binding_res(last, depth) if last.top else None

    def _binding_res(self, binding: _Binding, depth: int) -> Res:
        if binding.value is None:
            return binding.res
        res = self.resolve(binding.value, depth + 1)
        if binding.unpack == -1:  # for x in <QuerySet>
            return ("inst", res[1]) if res and res[0] == "qs" else None
        if binding.unpack is not None:
            return ("inst", res[1]) if res and res[0] == "pair" and binding.unpack == 0 else None
        return res

    def resolve(self, node: ast.expr, depth: int = 0) -> Res:
        if depth > 20:
            return None
        checker = self.checker
        if isinstance(node, ast.Await):
            return self.resolve(node.value, depth + 1)
        if isinstance(node, ast.Name):
            model = checker.model_name(node.id)
            if model and node.id not in self.bindings:
                return ("cls", model)
            return self.lookup(node.id, node.lineno, depth)
        if isinstance(node, ast.Attribute):
            if node.attr in _MANAGERS:
                base = self.resolve(node.value, depth + 1)
                return ("qs", base[1]) if base and base[0] == "cls" else None
            if node.attr in checker.index.models and checker.is_module(node.value, self):
                return ("cls", node.attr)  # `models.Outbox` — 모듈 속성으로 닿은 모델
            return None
        if not isinstance(node, ast.Call):
            return None
        func = node.func
        if isinstance(func, ast.Attribute):
            if func.attr == "get_model" and node.args:
                last = node.args[-1]
                if isinstance(last, ast.Constant) and isinstance(last.value, str):
                    return ("cls", last.value.rsplit(".", 1)[-1])
            base = self.resolve(func.value, depth + 1)
            if base is None or base[0] not in ("qs", "cls"):
                return None
            if base[0] == "cls" and func.attr == "unscoped":
                return ("qs", base[1])
            if base[0] != "qs":
                return None
            if func.attr in _QS_METHODS:
                return base
            if func.attr in _INST_METHODS:
                return ("inst", base[1])
            if func.attr in _PAIR_METHODS:
                return ("pair", base[1])
            return None
        if isinstance(func, ast.Name):
            if func.id == "super":
                return self.lookup("self", node.lineno, depth)
            model = checker.model_name(func.id)
            if model and func.id not in self.bindings:
                return ("inst", model)
            if func.id in _INST_FUNCS and node.args:
                cls = self.resolve(node.args[0], depth + 1)
                return ("inst", cls[1]) if cls and cls[0] == "cls" else None
            annotation = checker.index.returns_of(checker.path, func.id, checker.imported)
            if annotation is not None:
                return checker.from_annotation(annotation)
        return None


class _Module:
    def __init__(self, path: Path, tree: ast.Module, source: str, index: Index) -> None:
        self.path = path
        self.tree = tree
        self.index = index
        self.lines = source.splitlines()
        aliases = _import_aliases(tree)
        self.aliases = {k: v for k, v in aliases.items() if v in index.models}
        self.imported = _imported_names(tree) | set(aliases)
        self.all_aliases = aliases
        self.modules = _module_names(tree)
        self.violations: list[Violation] = []
        self.scope_stack: list[_Scope] = []

    def is_module(self, node: ast.expr, scope: _Scope) -> bool:
        """`node` 가 import 로 묶인 이름(또는 그 속성 사슬)인가 — 지역에서 다시 묶이지 않음."""
        while isinstance(node, ast.Attribute):
            node = node.value
        return (
            isinstance(node, ast.Name)
            and node.id in self.modules
            and node.id not in scope.bindings
            and self.model_name(node.id) is None
        )

    def callee(self, func: ast.expr, scope: _Scope, depth: int = 0) -> str | None:
        """부르는 함수의 원래 이름 — import 별칭·모듈 속성(`scoped.scoped_update`)·지역 대입
        (`su = scoped_update`)을 푼다."""
        if isinstance(func, ast.Attribute):
            return func.attr
        if not isinstance(func, ast.Name) or depth > 5:
            return None
        values = [b.value for b in scope.bindings.get(func.id, []) if b.value is not None]
        if values:
            names = {self.callee(v, scope, depth + 1) for v in values}
            return names.pop() if len(names) == 1 else None
        if func.id not in scope.bindings and scope.parent is not None:
            return self.callee(func, scope.parent, depth + 1)
        return self.all_aliases.get(func.id, func.id)

    def model_name(self, name: str) -> str | None:
        name = self.aliases.get(name, name)
        return name if name in self.index.models else None

    def from_annotation(self, node: ast.expr) -> Res:
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            try:
                node = ast.parse(node.value, mode="eval").body
            except SyntaxError:
                return None
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):  # X | None
            for side in (node.left, node.right):
                if not (isinstance(side, ast.Constant) and side.value is None):
                    return self.from_annotation(side)
            return None
        if isinstance(node, ast.Subscript):
            outer = _name(node.value)
            inner = node.slice
            if outer in ("QuerySet", "Manager", "BaseManager") and isinstance(inner, ast.Name):
                model = self.model_name(inner.id)
                return ("qs", model) if model else None
            if outer == "Optional":
                return self.from_annotation(inner)
            return None
        name = _name(node)
        if not name or name in _OPAQUE:
            return None
        model = self.model_name(name)
        # 모델이 아닌 타입 주석(`record: logging.LogRecord`)은 모델 아닌 객체로 본다.
        return ("inst", model) if model else ("obj", name)

    # --- 검사 ---

    def run(self) -> list[Violation]:
        self._visit_scope(self.tree, "<module>", None, None)
        self._check_admin()
        return self.violations

    def _visit_scope(
        self, node: ast.AST, qualname: str, self_res: Res, parent: _Scope | None
    ) -> None:
        scope = _Scope(self, node, qualname, self_res, parent)
        for child in _scope_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                self._method(child, child.name, None, scope)
            elif isinstance(child, ast.ClassDef):
                self._visit_class(child, qualname, scope)
            else:
                self._check_node(child, scope)

    def _visit_class(self, node: ast.ClassDef, qualname: str, parent: _Scope) -> None:
        name = f"{qualname}.{node.name}".removeprefix("<module>.")
        self_res: Res = (
            ("inst", node.name) if node.name in self.index.models else ("obj", node.name)
        )
        for stmt in node.body:
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                self._method(stmt, f"{name}.{stmt.name}", self_res, parent)
            elif isinstance(stmt, ast.ClassDef):
                self._visit_class(stmt, name, parent)

    def _method(self, node: ast.AST, qualname: str, self_res: Res, parent: _Scope) -> None:
        scope = _Scope(self, node, qualname, self_res, parent)
        for child in _scope_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                self._method(child, f"{qualname}.{child.name}", None, scope)
            elif isinstance(child, ast.ClassDef):
                self._visit_class(child, qualname, scope)
            else:
                self._check_node(child, scope)

    def _report(self, node: ast.AST, rule: str, message: str, scope: _Scope, res: Res) -> None:
        line = getattr(node, "lineno", 0)
        end = getattr(node, "end_lineno", None) or line
        model = res[1] if res and res[0] != "obj" else "?"
        self.violations.append(
            Violation(str(self.path), line, rule, message, scope.qualname, model, end)
        )

    def _write(
        self,
        node: ast.AST,
        rule: str,
        what: str,
        res: Res,
        touched: frozenset[str] | None,
        scope: _Scope,
    ) -> None:
        """receiver `res` 에 열 `touched`(None 이면 동적)를 쓰는 자리를 판정한다."""
        if res is not None and res[0] != "obj" and res[1] in self.index.targets:
            columns = self.index.targets[res[1]]
            if touched is None or touched & columns or ALL_COLUMNS in columns:
                self._report(node, rule, f"{res[1]} 상태 쓰기 {what} — 전이표를 거친다", scope, res)
            return
        if res is not None:  # 다른 모델·모델 아닌 객체
            return
        if touched is None or touched & self.index.protected:
            self._report(
                node,
                rule,
                f"receiver 를 해석하지 못한 상태 열 쓰기 {what} — 타입 주석이나 not-target 표지",
                scope,
                res,
            )

    def _check_node(self, node: ast.AST, scope: _Scope) -> None:
        if isinstance(node, (ast.Assign, ast.AugAssign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                for t in ast.walk(target):
                    if isinstance(t, ast.Attribute) and isinstance(t.ctx, ast.Store):
                        res = scope.resolve(t.value)
                        self._write(t, "S002", f".{t.attr} =", res, frozenset({t.attr}), scope)
        elif isinstance(node, ast.Call):
            self._check_call(node, scope)
        elif isinstance(node, ast.Name) and node.id == "RawSQL":
            self._report(node, "S004", "RawSQL — 상태 열을 날 SQL 로 쓸 수 있다", scope, None)

    def _check_call(self, node: ast.Call, scope: _Scope) -> None:
        func = node.func
        kwargs = {k.arg: k.value for k in node.keywords if k.arg}
        dynamic = any(k.arg is None for k in node.keywords)
        names = frozenset(kwargs)
        callee = self.callee(func, scope)
        if callee in _SCOPED_WRITES:
            func = ast.Name(id=callee, ctx=ast.Load())
        if isinstance(func, ast.Name):
            if func.id == "scoped_update" and node.args:
                res = scope.resolve(node.args[0])
                self._write(node, "S001", "scoped_update", res, None if dynamic else names, scope)
            elif func.id == "scoped_bulk_update" and node.args:
                fields = node.args[2] if len(node.args) > 2 else kwargs.get("fields")
                strings = _strings(fields)
                touched = frozenset(strings) if strings is not None else None
                res = scope.resolve(node.args[0])
                self._write(node, "S001", "scoped_bulk_update", res, touched, scope)
            elif func.id == "scoped_bulk_create" and node.args:
                res = scope.resolve(node.args[0])
                self._write(node, "S001", "scoped_bulk_create", res, None, scope)
            elif func.id == "setattr" and len(node.args) >= 2:
                attr = node.args[1]
                touched = (
                    frozenset({attr.value})
                    if isinstance(attr, ast.Constant) and isinstance(attr.value, str)
                    else None
                )
                self._write(node, "S002", "setattr", scope.resolve(node.args[0]), touched, scope)
            return
        if not isinstance(func, ast.Attribute):
            return
        method = func.attr
        if method == "cursor":
            self._report(node, "S004", "cursor() — 상태 열을 날 SQL 로 쓸 수 있다", scope, None)
            return
        if method == "RawSQL":
            self._report(node, "S004", "RawSQL — 상태 열을 날 SQL 로 쓸 수 있다", scope, None)
            return
        if method not in {
            "update",
            "_update",
            "create",
            "get_or_create",
            "update_or_create",
            "bulk_update",
            "bulk_create",
            "save",
            "raw",
            "extra",
        }:
            return
        res = scope.resolve(func.value)
        if method == "update" and _name(func.value) in _QS_CLASSES and node.args:
            # `QuerySet.update(qs, status=…)` — 첫 인자가 receiver
            receiver = scope.resolve(node.args[0])
            self._write(node, "S001", ".update()", receiver, None if dynamic else names, scope)
        elif method == "update":
            if not node.args:  # dict.update(다른 사전) 같은 것은 QuerySet.update 가 아니다
                self._write(node, "S001", ".update()", res, None if dynamic else names, scope)
            elif self._target(res):  # 대상 QuerySet 의 위치 인자 쓰기
                self._write(node, "S001", ".update()", res, None, scope)
        elif method == "_update":
            self._write(node, "S001", "._update()", res, None, scope)
        elif method == "create":
            touched = None if dynamic else names
            if touched is not None and res and res[0] == "qs":
                touched = self._past_initial(res[1], kwargs)
            if res is None or res[0] == "qs":
                self._write(node, "S001", ".create()", res, touched, scope)
        elif method in _PAIR_METHODS:
            touched = None if dynamic else self._defaults(kwargs)
            self._write(node, "S001", f".{method}()", res, touched, scope)
        elif method == "bulk_update":
            fields = node.args[1] if len(node.args) > 1 else kwargs.get("fields")
            strings = _strings(fields)
            touched = frozenset(strings) if strings is not None else None
            self._write(node, "S001", ".bulk_update()", res, touched, scope)
        elif method == "bulk_create":
            self._write(node, "S001", ".bulk_create()", res, None, scope)
        elif method == "save":
            saved: ast.expr = func.value
            args = list(node.args)
            if res is not None and res[0] == "cls":  # `Outbox.save(row, …)` — 첫 인자가 receiver
                if not args:
                    return
                saved = args.pop(0)
                res = ("inst", res[1])
            strings = _strings(kwargs.get("update_fields"))
            touched = frozenset(strings) if strings is not None else None
            if args:
                # Django 5.2 는 위치 인자(force_insert, force_update, using, update_fields)를
                # 받는다. 대상 모델로 해석된 receiver 만 잡는다 — 그 밖(통합 문서 등)은 다른 객체.
                if not self._target(res):
                    return
                touched = None
            elif _is_true(kwargs.get("force_insert")) and self._initial_checked(
                node, saved, res, scope
            ):
                return  # 새 행 — 같은 객체·같은 표의 `check_initial` 이 앞에서 첫 상태를 지켰다
            self._write(node, "S003", ".save()", res, touched, scope)
        elif method in ("raw", "extra"):
            self._write(node, "S004", f".{method}()", res, None, scope)

    def _target(self, res: Res) -> bool:
        return res is not None and res[0] != "obj" and res[1] in self.index.targets

    def _initial_checked(self, save: ast.Call, receiver: ast.expr, res: Res, scope: _Scope) -> bool:
        """`save(force_insert=True)` 앞에서 같은 함수가 **그 객체**에 **그 모델의 전이표**
        `check_initial` 을 불렀는가 — `<표>.check_initial(<상태>, <객체>)`(또는 `obj=`)나
        `<표>.check_initial(<객체>.<상태 열>)`."""
        if not isinstance(receiver, ast.Name) or res is None or res[0] != "inst":
            return False
        model = res[1]
        columns = self.index.targets.get(model, frozenset())
        for call in ast.walk(scope.node):
            if not (
                isinstance(call, ast.Call)
                and isinstance(call.func, ast.Attribute)
                and call.func.attr == "check_initial"
                and call.lineno < save.lineno
                and self.index.machines.get(_name(call.func.value) or "") == model
            ):
                continue
            obj = call.args[1] if len(call.args) > 1 else None
            obj = obj or next((k.value for k in call.keywords if k.arg == "obj"), None)
            if isinstance(obj, ast.Name) and obj.id == receiver.id:
                return True
            first = call.args[0] if call.args else None
            if (
                isinstance(first, ast.Attribute)
                and isinstance(first.value, ast.Name)
                and first.value.id == receiver.id
                and first.attr in columns
            ):
                return True
        return False

    def _past_initial(self, model: str, kwargs: dict[str, ast.expr]) -> frozenset[str]:
        """`create(status=<initial 안>)` 은 보호 열을 쓰지 않은 것으로 본다."""
        columns = self.index.targets.get(model, frozenset())
        initial = self.index.initial.get(model, frozenset())
        touched = set(kwargs)
        for column in columns & touched:
            value = kwargs[column]
            literal = value.value if isinstance(value, ast.Constant) else _name(value)
            if isinstance(literal, str) and literal.lower() in initial:
                touched.discard(column)
        return frozenset(touched)

    @staticmethod
    def _defaults(kwargs: dict[str, ast.expr]) -> frozenset[str] | None:
        touched = {k for k in kwargs if k not in ("defaults", "create_defaults")}
        for key in ("defaults", "create_defaults"):
            if key not in kwargs:
                continue
            value = kwargs[key]
            if not isinstance(value, ast.Dict) or None in value.keys:
                return None
            keys = _dict_keys(value)
            if len(keys) != len(value.keys):
                return None
            touched.update(keys)
        return frozenset(touched)

    def _check_admin(self) -> None:
        """대상 모델을 등록한 `ModelAdmin` 은 보호 열을 `readonly_fields` 에 둔다."""
        admins: dict[str, ast.ClassDef] = {
            n.name: n for n in self.tree.body if isinstance(n, ast.ClassDef)
        }
        module_scope = _Scope(self, ast.Module(body=[], type_ignores=[]), "<module>", None, None)
        # `@admin.register(M)` 의 호출은 클래스 쪽에서 본다 — 아래 호출 꼴로 다시 보지 않는다.
        decorators = {
            id(d)
            for n in _nodes(self.tree, ast.ClassDef)
            if isinstance(n, ast.ClassDef)
            for d in n.decorator_list
        }
        for node in _nodes(self.tree, ast.ClassDef, ast.Call):
            pairs: list[tuple[ast.expr, ast.ClassDef | None, ast.AST]] = []
            if id(node) in decorators:
                continue
            if isinstance(node, ast.ClassDef):
                for deco in node.decorator_list:
                    if isinstance(deco, ast.Call) and _name(deco.func) == "register":
                        pairs.extend((arg, node, deco) for arg in deco.args)
            elif (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "register"
                and _name(node.func.value) in ("site", "admin")
                and node.args
            ):
                admin_cls = admins.get(_name(node.args[1]) or "") if len(node.args) > 1 else None
                models = node.args[0].elts if isinstance(node.args[0], ast.List) else [node.args[0]]
                pairs.extend((m, admin_cls, node) for m in models)
            for model_node, admin_cls, at in pairs:
                model = self.model_name(_name(model_node) or "")
                if model is None or model not in self.index.targets:
                    continue
                if ALL_COLUMNS in self.index.targets[model]:
                    bases = {_name(b) for b in admin_cls.bases} if admin_cls else set()
                    if "ReadOnlyAdmin" not in bases:
                        self._report(
                            at,
                            "S005",
                            f"{model} 관리 화면은 ReadOnlyAdmin 으로만 등록한다",
                            module_scope,
                            ("cls", model),
                        )
                    continue
                readonly = set(_strings(_class_attr(admin_cls, "readonly_fields")) or [])
                if not self.index.targets[model] <= readonly:
                    self._report(
                        at,
                        "S005",
                        f"{model} 관리 화면은 상태 열을 readonly_fields 에 둔다",
                        module_scope,
                        ("cls", model),
                    )


def _class_attr(node: ast.ClassDef | None, name: str) -> ast.expr | None:
    for stmt in node.body if node else []:
        if isinstance(stmt, ast.Assign) and any(_name(t) == name for t in stmt.targets):
            return stmt.value
        if isinstance(stmt, ast.AnnAssign) and _name(stmt.target) == name:
            return stmt.value
    return None


def _scope_nodes(node: ast.AST) -> Iterator[ast.AST]:
    """범위 안의 노드 — 안쪽 함수·클래스는 그 자체만 내고 속으로 들어가지 않는다."""
    stack = _kids(node)[::-1]
    while stack:
        child = stack.pop()
        yield child
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        stack.extend(_kids(child)[::-1])


def _kids(node: ast.AST) -> list[ast.AST]:
    """`_nodes` 가 남긴 자식 목록(없으면 새로 만든다)."""
    found: list[ast.AST] | None = getattr(node, "_kit_children", None)
    return found if found is not None else _children(node)


def _in_scope(path: Path, tree: ast.Module, index: Index) -> bool:
    """대상 모델을 이름으로 import 하거나, import 한 모듈의 속성으로 대상 모델에 닿거나
    (`models.Outbox`), `get_model` 을 부르는(이름이 리터럴이 아니어도) 파일과 대상의 앱 전부."""
    if path.parts[-2:] in _ALLOWED_FILES:
        return False
    if _imported_names(tree) & set(index.targets):
        return True
    modules = _module_names(tree)
    for node in _nodes(tree, ast.Attribute):
        if isinstance(node, ast.Attribute) and node.attr == "get_model":
            return True
        if isinstance(node, ast.Attribute) and node.attr in index.targets:
            base: ast.expr = node.value
            while isinstance(base, ast.Attribute):
                base = base.value
            if isinstance(base, ast.Name) and base.id in modules:
                return True
    apps = {_app_dir(index.models[t]) for t in index.targets if t in index.models}
    return any(app in path.parents for app in apps)


def _marks(
    path: Path, lines: list[str], index: Index
) -> tuple[list[Violation], dict[int, str], bool]:
    """표지를 읽는다 — (표지 잘못, 줄 → not-target 모델, 마이그레이션 표지 있음)."""
    bad: list[Violation] = []
    not_target: dict[int, str] = {}
    migration = False
    for number, text in enumerate(lines, 1):
        match = _MARK.search(text)
        if not match:
            continue
        kind, rest = match["kind"], match["rest"]
        if not _REASON.search(rest):
            bad.append(
                Violation(str(path), number, "S000", f"`transitions: {kind}` 표지에 까닭이 없다")
            )
            continue
        if kind == "migration":
            if "migrations" in path.parts:
                migration = True
            else:
                bad.append(
                    Violation(str(path), number, "S000", "migration 표지는 마이그레이션에만")
                )
        elif kind == "not-target":
            model = rest.split()[0] if rest.split() else ""
            if model not in index.models:
                bad.append(
                    Violation(str(path), number, "S000", f"not-target 표지의 모르는 모델 {model!r}")
                )
            elif model in index.targets:
                bad.append(
                    Violation(str(path), number, "S000", f"not-target 표지의 {model} 는 대상이다")
                )
            else:
                not_target[number] = model
        else:
            bad.append(Violation(str(path), number, "S000", f"모르는 표지 `transitions: {kind}`"))
    return bad, not_target, migration


Parsed = tuple[dict[Path, str], dict[Path, ast.Module]]  # (파일 → 원문, 파일 → 구문 트리)


def parse_paths(paths: Iterable[Path]) -> Parsed:
    """검사할 파일을 읽고 구문 트리로 만든다. 같은 파일을 여러 번 훑는 쪽(시험)이 한 번 만들어
    `check_parsed` 에 나눠 준다."""
    sources: dict[Path, str] = {}
    trees: dict[Path, ast.Module] = {}
    for path in python_files(paths):
        sources[path] = path.read_text(encoding="utf-8")
        trees[path] = ast.parse(sources[path], filename=str(path))
    return sources, trees


def check_paths(paths: Iterable[Path]) -> list[Violation]:
    return check_parsed(parse_paths(paths))


def check_parsed(parsed: Parsed) -> list[Violation]:
    # 노드 수십만 개를 만드는 동안 순환 수거가 큰 힙(시험 묶음 한가운데)을 계속 훑지 않게 끈다.
    was_enabled = gc.isenabled()
    gc.disable()
    try:
        return _check_parsed(parsed)
    finally:
        _WALKED.clear()
        if was_enabled:
            gc.enable()


def _check_parsed(parsed: Parsed) -> list[Violation]:
    sources, trees = parsed
    index = build_index(trees)
    violations: list[Violation] = []
    for path, tree in trees.items():
        lines = sources[path].splitlines()
        bad, not_target, migration = _marks(path, lines, index)
        violations.extend(bad)
        violations.extend(_trusted_calls(path, tree))
        if not _in_scope(path, tree, index):
            continue
        for v in _Module(path, tree, sources[path], index).run():
            if migration:
                continue
            if any(n in not_target for n in range(v.line, v.end + 1)):
                continue
            violations.append(v)
    return sorted(violations)


def _trusted_calls(path: Path, tree: ast.Module) -> list[Violation]:
    """S006 — 신뢰된 쓰기 진입점을 허용 폴더 밖에서 부름. 정의한 `core/ops.py` 는 뺀다."""
    if path.parts[-2:] == ("core", "ops.py"):
        return []
    found: list[Violation] = []
    for node in _nodes(tree, ast.Call):
        if not isinstance(node, ast.Call):
            continue
        name = _name(node.func)
        folders = _TRUSTED_CALLS.get(name or "")
        if folders is None or folders & set(path.parts[:-1]):
            continue
        where = "·".join(sorted(folders))
        found.append(
            Violation(
                str(path),
                node.lineno,
                "S006",
                f"{name}() 는 {where} 모듈에서만 부른다 — 신뢰된 쓰기 진입점",
            )
        )
    return found


def load_moves(path: Path) -> Counter[str]:
    if not path.exists():
        return Counter()
    lines = (
        line.split("#", 1)[0].strip() for line in path.read_text(encoding="utf-8").splitlines()
    )
    return Counter(line for line in lines if line)


def main(argv: Sequence[str], parsed: Parsed | None = None) -> int:
    """`parsed` 가 있으면 경로 인자(`<경로>...`)를 읽는 대신 그것을 검사한다(시험이 나눠 쓴다)."""
    args = list(argv)
    moves_path = MOVES
    listing = "--list" in args
    if listing:
        args.remove("--list")
    if "--moves" in args:
        at = args.index("--moves")
        moves_path = Path(args[at + 1])
        del args[at : at + 2]
    if not args and parsed is None:
        print("사용: check_transitions.py [--moves <파일>] [--list] <경로>...", file=sys.stderr)
        return 2
    violations = check_parsed(parsed) if parsed is not None else check_paths(Path(a) for a in args)
    if listing:
        for key in sorted(v.key for v in violations):
            print(key)
        return 0
    moves = load_moves(moves_path)
    found = Counter(v.key for v in violations)
    new_keys = found - moves
    gone = moves - found
    budget = Counter(new_keys)
    for v in violations:
        if budget[v.key] > 0:
            budget[v.key] -= 1
            print(v)
    for key in sorted(gone.elements()):
        print(f"{moves_path.name}: 옮긴 자리 — 목록에서 지운다: {key}")
    if new_keys or gone:
        print(
            f"상태 쓰기 위반 {sum(new_keys.values())}건, 지울 목록 줄 {sum(gone.values())}건",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
