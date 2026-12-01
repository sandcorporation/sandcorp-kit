"""어댑터 생성 정적 검사(spec/modules/core.md 「확장」 불변식 ② — 공통 해석 경계 밖 생성 금지).

    python tools/check_adapters.py <경로>...

어댑터 인스턴스는 공통 해석 경계(`core/ext/boundary.py` 의 `resolve`)만 만든다. 이 검사기는 그
경계를 비켜 가는 길을 미리 잡는다. AST 가 못 잡는 동적 경로(문자열을 조립한 import)는 실행 중
경계가 잡는다 — 경계 밖에서 만든 인스턴스는 `override`(④·⑤)·`resolve` 어디에도 들어가지 못한다.

어댑터 클래스: 검사하는 파일에서 `Adapter` 를 (간접으로라도) 상속한 클래스, 그리고 `slots.py` 의
`Slot(..., adapters={...})`·`slot.adapter(이름, "점.경로")` 이름표에 적힌 클래스(고객 어댑터).

  A001  어댑터 클래스 직접 호출 — `SolapiChannel(...)`·`solapi.SolapiChannel(...)`
  A002  어댑터 클래스 별칭 — `X = SolapiChannel`·`from … import SolapiChannel as X`
  A003  우회로 얻기 — `functools.partial(어댑터, …)`·`getattr(m, "어댑터")`·
        `import_string("…어댑터")`·`importlib.import_module("어댑터 모듈")`
  A004  `slots.py` 의 어댑터 모듈 import — 이름표는 점 경로 문자열만

예외: `core/ext/boundary.py`·`core/ext/testing.py`·`tests/` 아래(키트·데모 시험). 꼭 필요한 줄은
끝에 `# check_adapters: allow — <까닭>`.
"""

from __future__ import annotations

import ast
import re
import sys
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path

_ALLOW_REASON = re.compile(r"check_adapters: allow\s*[—-]\s*\S")
BASE = "Adapter"
SLOTS_FILE = "slots.py"
EXEMPT_SUFFIXES = (("core", "ext", "boundary.py"), ("core", "ext", "testing.py"))
DYNAMIC_IMPORTS = {"import_string", "import_module"}


@dataclass(frozen=True, order=True)
class Violation:
    path: str
    line: int
    rule: str
    message: str

    def __str__(self) -> str:
        return f"{self.path}:{self.line}: {self.rule} {self.message}"


@dataclass
class Known:
    """검사하는 파일 전체에서 모은 어댑터 클래스 이름·모듈·점 경로."""

    classes: set[str] = field(default_factory=set)
    modules: set[str] = field(default_factory=set)
    paths: set[str] = field(default_factory=set)

    def is_module(self, name: str) -> bool:
        return name in self.modules

    def is_path(self, name: str) -> bool:
        return name in self.paths or name in self.modules


def python_files(paths: Iterable[Path]) -> Iterator[Path]:
    for root in paths:
        if root.is_file():
            yield root
        else:
            yield from sorted(p for p in root.rglob("*.py") if "node_modules" not in p.parts)


def exempt(path: Path) -> bool:
    if "tests" in path.parts:
        return True
    return any(path.parts[-len(s) :] == s for s in EXEMPT_SUFFIXES)


def module_name(path: Path) -> str:
    """`src/sandcorp_kit/notify/smtp.py` → `sandcorp_kit.notify.smtp`(src·example 뿌리 기준)."""
    parts = list(path.with_suffix("").parts)
    for root in ("src", "example"):
        if root in parts:
            parts = parts[len(parts) - parts[::-1].index(root) :]
            break
    if parts and parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def _base_names(node: ast.ClassDef) -> Iterator[str]:
    for base in node.bases:
        if isinstance(base, ast.Name):
            yield base.id
        elif isinstance(base, ast.Attribute):
            yield base.attr
        elif isinstance(base, ast.Subscript):  # Generic[...] 꼴
            value = base.value
            if isinstance(value, ast.Name):
                yield value.id


def _labels(tree: ast.Module) -> Iterator[str]:
    """`slots.py` 이름표의 점 경로 — `adapters={...}` 값과 `.adapter(이름, "경로")`."""
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        for keyword in node.keywords:
            if keyword.arg == "adapters" and isinstance(keyword.value, ast.Dict):
                for value in keyword.value.values:
                    if isinstance(value, ast.Constant) and isinstance(value.value, str):
                        yield value.value
        func = node.func
        if isinstance(func, ast.Attribute) and func.attr == "adapter" and len(node.args) == 2:
            value = node.args[1]
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                yield value.value


def collect(trees: Sequence[tuple[Path, ast.Module]]) -> Known:
    known = Known()
    bases: dict[str, tuple[str, set[str]]] = {}  # 클래스 → (모듈, 바탕 이름)
    for path, tree in trees:
        if exempt(path):  # 시험의 흉내 어댑터는 키트·고객 어댑터가 아니다
            continue
        module = module_name(path)
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef):
                bases[node.name] = (module, set(_base_names(node)))
        if path.name == SLOTS_FILE:
            for label in _labels(tree):
                known.paths.add(label)
                mod, _, cls = label.rpartition(".")
                known.classes.add(cls)
                known.modules.add(mod)
    adapters = {BASE}
    changed = True
    while changed:  # 간접 상속까지
        changed = False
        for name, (_, parents) in bases.items():
            if name not in adapters and parents & adapters:
                adapters.add(name)
                changed = True
    adapters.discard(BASE)
    for name in adapters:
        module = bases[name][0]
        known.classes.add(name)
        known.modules.add(module)
        known.paths.add(f"{module}.{name}")
    return known


def _call_name(func: ast.expr) -> str | None:
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return None


def _ref_name(node: ast.expr) -> str | None:
    """`SolapiChannel`·`solapi.SolapiChannel` → 클래스 이름."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def _const(node: ast.expr) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _imported(node: ast.Import | ast.ImportFrom) -> Iterator[str]:
    if isinstance(node, ast.Import):
        for alias in node.names:
            yield alias.name
        return
    if node.level or node.module is None:
        return
    yield node.module
    for alias in node.names:
        yield f"{node.module}.{alias.name}"


def check_tree(tree: ast.Module, path: str, known: Known, *, slots: bool) -> list[Violation]:
    found: list[Violation] = []

    def add(node: ast.AST, rule: str, message: str) -> None:
        found.append(Violation(path, getattr(node, "lineno", 0), rule, message))

    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            name = _call_name(node.func)
            if name in known.classes:
                add(node, "A001", f"어댑터 {name} 직접 생성 — slot.resolve 로")
            elif name == "partial" and node.args and _ref_name(node.args[0]) in known.classes:
                add(node, "A003", f"partial({_ref_name(node.args[0])}) — slot.resolve 로")
            elif name == "getattr" and len(node.args) >= 2:
                attr = _const(node.args[1])
                if attr in known.classes:
                    add(node, "A003", f"getattr 로 어댑터 {attr} 를 얻는다")
            elif name in DYNAMIC_IMPORTS and node.args:
                target = _const(node.args[0])
                if target is not None and known.is_path(target):
                    add(node, "A003", f"{name}({target!r}) — 어댑터는 경계가 import 한다")
        elif isinstance(node, ast.Assign | ast.AnnAssign):
            value = node.value
            if value is not None and isinstance(value, ast.Name | ast.Attribute):
                name = _ref_name(value)
                if name in known.classes:
                    add(node, "A002", f"어댑터 {name} 의 별칭")
        elif isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if alias.name in known.classes and alias.asname and alias.asname != alias.name:
                    add(node, "A002", f"어댑터 {alias.name} 를 {alias.asname} 로 import")
        if slots and isinstance(node, ast.Import | ast.ImportFrom):
            bad = next((m for m in _imported(node) if known.is_path(m)), None)
            if bad is not None:
                add(node, "A004", f"slots.py 가 어댑터 {bad} 를 import — 이름표는 점 경로 문자열")
    return found


def check_paths(paths: Iterable[Path]) -> list[Violation]:
    files = list(python_files(paths))
    sources = {p: p.read_text(encoding="utf-8") for p in files}
    trees = [(p, ast.parse(sources[p], filename=str(p))) for p in files]
    known = collect(trees)
    violations: list[Violation] = []
    for path, tree in trees:
        if exempt(path):
            continue
        lines = sources[path].splitlines()
        for violation in check_tree(tree, str(path), known, slots=path.name == SLOTS_FILE):
            if not _ALLOW_REASON.search(lines[violation.line - 1]):
                violations.append(violation)
    return sorted(set(violations))


def main(argv: Sequence[str]) -> int:
    if not argv:
        print("사용: check_adapters.py <경로>...", file=sys.stderr)
        return 2
    violations = check_paths(Path(a) for a in argv)
    for violation in violations:
        print(violation)
    if violations:
        print(f"어댑터 생성 규칙 위반 {len(violations)}건", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
