"""테넌트 격리 AST 검사기(`TenantScoped` 규칙 ①–③, spec/modules/core.md).

    python tools/check_tenancy.py <경로>...

막는 것:
  T000  까닭 없는 `# check_tenancy: allow`.
  T001  `raw()`·`extra()`·`RawSQL`(별칭 import 포함)·`.cursor()`·`query.add_extra()`·
        `Func`/`Aggregate`/`Transform`(과 그 하위 클래스)의 `template`·DB-API 연결
        (`connection.connection`) — 문맥 테넌트 거름을 건너뛰는 날 SQL 이다.
  T002  `_base_manager`·`_meta.base_manager` — 거르지 않는 매니저를 직접 쓴다.
        위 금지 이름은 문자열 상수로 꺼내도(`getattr(x, "<이름>")`·`attrgetter("<이름>")`) 잡는다.
  T003  FK 대량 변경 — `QuerySet.update(<FK>=…)`·`bulk_update()`·`bulk_create()`.
        `sandcorp_kit.core.scoped` 의 `scoped_update`·`scoped_bulk_*` 를 쓴다.
  T004  직접 ID 조회 — `.objects.get(pk=|id=)`·`get_object_or_404()`. `get_scoped` 를 쓴다.

FK 이름은 검사하는 파일들의 `ForeignKey`/`OneToOneField` 선언에서 모은다. `<이름>_id=`,
`tenant=`, `**값` 도 FK 변경으로 본다(정적으로 확인할 수 없다).
`tests` 폴더와 `test_*.py` 는 건너뛴다 — 시험은 우회 길을 일부러 부른다.
우회는 `Model.unscoped(reason=…)` 로 한다(감사에 남는다). 키트 안에서 그 줄이 정말 필요하면
줄 끝에 `# check_tenancy: allow — <까닭>` 을 단다(까닭이 없으면 T000).
"""

from __future__ import annotations

import ast
import re
import sys
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path

ALLOW_MARK = "check_tenancy: allow"
# 까닭: 표시 뒤 「—」 또는 「-」 와 글자.
_ALLOW_REASON = re.compile(r"check_tenancy: allow\s*[—-]\s*\S")
_FK_CALLS = frozenset({"ForeignKey", "OneToOneField"})
_ID_KWARGS = frozenset({"pk", "id"})
_LOOKUP_MANAGERS = frozenset({"objects", "_default_manager"})
_RAW = "T001"
_MANAGER = "T002"
# 문자열로 꺼내도 잡는 금지 이름 → 규칙.
_FORBIDDEN_NAMES = {
    "RawSQL": _RAW,
    "raw": _RAW,
    "extra": _RAW,
    "cursor": _RAW,
    "add_extra": _RAW,
    "_base_manager": _MANAGER,
    "base_manager": _MANAGER,
    "bulk_update": "T003",
    "bulk_create": "T003",
}
_NAME_GETTERS = frozenset({"getattr", "attrgetter", "methodcaller"})
# 날 SQL `template` 을 받는 식 클래스. 검사하는 파일의 하위 클래스도 더한다.
_SQL_TEMPLATE_BASES = frozenset({"Func", "Aggregate", "Transform"})


@dataclass(frozen=True, order=True)
class Violation:
    path: str
    line: int
    rule: str
    message: str

    def __str__(self) -> str:
        return f"{self.path}:{self.line}: {self.rule} {self.message}"


def python_files(paths: Iterable[Path]) -> Iterator[Path]:
    for root in paths:
        files = (
            [root]
            if root.is_file()
            else sorted(p for p in root.rglob("*.py") if "node_modules" not in p.parts)
        )
        for path in files:
            parts = path.relative_to(root).parts if root.is_dir() else (path.name,)
            if "tests" in parts or path.name.startswith("test_"):
                continue
            yield path


def _call_name(func: ast.expr) -> str | None:
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return None


def foreign_key_names(classes: Iterable[ast.ClassDef]) -> set[str]:
    names = {"tenant"}
    for node in classes:
        for stmt in node.body:
            target, value = None, None
            if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1:
                target, value = stmt.targets[0], stmt.value
            elif isinstance(stmt, ast.AnnAssign):
                target, value = stmt.target, stmt.value
            if (
                isinstance(target, ast.Name)
                and isinstance(value, ast.Call)
                and _call_name(value.func) in _FK_CALLS
            ):
                names.add(target.id)
    return names


def _base_name(node: ast.expr) -> str | None:
    if isinstance(node, ast.Subscript):  # Generic[T] 같은 것
        node = node.value
    return _call_name(node)


def sql_template_classes(classes: Iterable[ast.ClassDef]) -> set[str]:
    """`template` 을 받는 식 클래스 이름 — 기본 셋과 검사하는 파일의 (전이) 하위 클래스."""
    bases: dict[str, set[str]] = {}
    for node in classes:
        names = {_base_name(b) for b in node.bases}
        bases.setdefault(node.name, set()).update(n for n in names if n)
    found = set(_SQL_TEMPLATE_BASES)
    grew = True
    while grew:
        grew = False
        for name, parents in bases.items():
            if name not in found and parents & found:
                found.add(name)
                grew = True
    return found


def _is_db_connection(node: ast.expr) -> bool:
    """`connection` · `<무엇>.connection` · `connections[...]` — Django DB 연결 객체."""
    if isinstance(node, ast.Name):
        return node.id == "connection"
    if isinstance(node, ast.Attribute):
        return node.attr == "connection"
    if isinstance(node, ast.Subscript):
        return _call_name(node.value) == "connections"
    return False


def _string_names(node: ast.Call) -> list[str]:
    """`getattr(x, "a")`·`attrgetter("a.b")` 가 꺼내는 이름들(문자열 상수만)."""
    name = _call_name(node.func)
    if name not in _NAME_GETTERS:
        return []
    args = (
        node.args[1:2]
        if name == "getattr"
        else node.args[:1]
        if name == "methodcaller"
        else node.args
    )
    found: list[str] = []
    for arg in args:
        if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
            found += arg.value.split(".")
    return found


def _chain_has_manager(node: ast.expr) -> bool:
    while isinstance(node, (ast.Attribute, ast.Call)):
        if isinstance(node, ast.Attribute):
            if node.attr in _LOOKUP_MANAGERS:
                return True
            node = node.value
        else:
            node = node.func
    return False


def _is_fk_kwarg(name: str | None, fk_names: set[str]) -> bool:
    if name is None:  # **값
        return True
    return name in fk_names or (name.endswith("_id") and name[:-3] in fk_names | {"tenant"})


def check_tree(
    tree: ast.Module,
    path: str,
    fk_names: set[str],
    template_classes: set[str] | None = None,
    nodes: Iterable[ast.AST] | None = None,
) -> list[Violation]:
    """`nodes` 는 `ast.walk(tree)` 를 이미 돈 결과(없으면 여기서 돈다)."""
    found: list[Violation] = []
    templated = template_classes if template_classes is not None else set(_SQL_TEMPLATE_BASES)

    def add(node: ast.AST, rule: str, message: str) -> None:
        found.append(Violation(path, getattr(node, "lineno", 0), rule, message))

    for node in ast.walk(tree) if nodes is None else nodes:
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if alias.name == "RawSQL" and alias.asname not in (None, "RawSQL"):
                    add(node, "T001", f"RawSQL 별칭({alias.asname}) 금지")
        if isinstance(node, ast.Name) and node.id == "RawSQL":
            add(node, "T001", "RawSQL 금지")
        elif isinstance(node, ast.Attribute):
            if node.attr == "RawSQL":
                add(node, "T001", "RawSQL 금지")
            elif node.attr == "add_extra":
                add(node, "T001", "query.add_extra() 금지 — extra() 와 같은 날 SQL")
            elif node.attr == "connection" and _is_db_connection(node.value):
                add(node, "T001", "DB-API 연결 직접 사용 금지 — 문맥 테넌트 거름을 건너뛴다")
            elif node.attr == "_base_manager" or (
                node.attr == "base_manager"
                and isinstance(node.value, ast.Attribute)
                and node.value.attr == "_meta"
            ):
                add(
                    node,
                    "T002",
                    f"{node.attr} 대신 Model.unscoped(reason=…) 를 쓴다(감사에 남는다)",
                )
        elif isinstance(node, ast.ClassDef) and {_base_name(b) for b in node.bases} & templated:
            for stmt in node.body:
                targets = stmt.targets if isinstance(stmt, ast.Assign) else []
                if isinstance(stmt, ast.AnnAssign):
                    targets = [stmt.target]
                if any(isinstance(t, ast.Name) and t.id == "template" for t in targets):
                    add(stmt, "T001", f"{node.name}.template 금지 — 날 SQL 틀")
        if not isinstance(node, ast.Call):
            continue
        name = _call_name(node.func)
        for got in _string_names(node):
            if got in _FORBIDDEN_NAMES:
                add(node, _FORBIDDEN_NAMES[got], f"문자열로 꺼낸 {got!r} 도 금지")
        if name in templated and any(k.arg == "template" for k in node.keywords):
            add(node, "T001", f"{name}(template=…) 금지 — 날 SQL 틀")
        is_method = isinstance(node.func, ast.Attribute)
        if is_method and name in ("raw", "extra", "cursor"):
            add(node, "T001", f"{name}() 금지 — 우회가 필요하면 Model.unscoped(reason=…)")
        elif is_method and name in ("bulk_update", "bulk_create"):
            add(node, "T003", f"{name}() 대신 scoped_{name}() 를 쓴다")
        elif is_method and name == "update":
            fks = [k.arg or "**" for k in node.keywords if _is_fk_kwarg(k.arg, fk_names)]
            if fks:
                add(node, "T003", f"update({', '.join(fks)}=…) 대신 scoped_update() 를 쓴다")
        elif name == "get_object_or_404":
            add(node, "T004", "get_object_or_404() 대신 get_scoped() 를 쓴다")
        elif (
            is_method
            and name == "get"
            and _chain_has_manager(node.func)
            and any(k.arg in _ID_KWARGS for k in node.keywords)
        ):
            add(node, "T004", "ID 직접 조회는 get_scoped() 로만 한다")
    return found


def _allowed(lines: Sequence[str], violation: Violation) -> bool:
    line = lines[violation.line - 1] if 0 < violation.line <= len(lines) else ""
    return _ALLOW_REASON.search(line) is not None


def _bare_allows(lines: Sequence[str], path: str) -> list[Violation]:
    return [
        Violation(path, n, "T000", "allow 에 까닭(— <까닭>)이 없다")
        for n, line in enumerate(lines, 1)
        if ALLOW_MARK in line and _ALLOW_REASON.search(line) is None
    ]


Parsed = dict[Path, tuple[str, ast.Module]]  # 파일 → (원문, 구문 트리)


def parse_paths(paths: Iterable[Path]) -> Parsed:
    """검사할 파일을 읽고 구문 트리로 만든다. 같은 파일을 여러 번 훑는 쪽(시험)이 한 번 만들어
    `check_parsed` 에 나눠 준다."""
    sources = {path: path.read_text(encoding="utf-8") for path in python_files(paths)}
    return {path: (text, ast.parse(text, filename=str(path))) for path, text in sources.items()}


def check_parsed(parsed: Parsed) -> list[Violation]:
    nodes = {path: list(ast.walk(tree)) for path, (_, tree) in parsed.items()}  # 트리마다 한 번만
    classes = [n for walked in nodes.values() for n in walked if isinstance(n, ast.ClassDef)]
    fk_names = foreign_key_names(classes)
    templated = sql_template_classes(classes)
    violations: list[Violation] = []
    for path, (text, tree) in parsed.items():
        lines = text.splitlines()
        violations += [
            v
            for v in check_tree(tree, str(path), fk_names, templated, nodes[path])
            if not _allowed(lines, v)
        ]
        violations += _bare_allows(lines, str(path))
    return sorted(violations)


def check_paths(paths: Iterable[Path]) -> list[Violation]:
    return check_parsed(parse_paths(paths))


def main(argv: Sequence[str]) -> int:
    if not argv:
        print("사용: check_tenancy.py <경로>...", file=sys.stderr)
        return 2
    violations = check_paths(Path(a) for a in argv)
    for violation in violations:
        print(violation)
    if violations:
        print(f"테넌트 규칙 위반 {len(violations)}건", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
