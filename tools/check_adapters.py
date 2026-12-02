"""어댑터 생성 정적 검사(spec/modules/core.md 「확장」 불변식 ② — 공통 해석 경계 밖 생성 금지).

    python tools/check_adapters.py <경로>...

어댑터 인스턴스는 공통 해석 경계(`core/ext/boundary.py` 의 `resolve`)만 만든다. 이 검사기는 그
경계를 비켜 가는 **흔한 꼴만** 잡는다 — 이름·속성·상수 문자열로 어댑터 클래스가 드러나는 자리.
변수에 든 이름(`getattr(m, name)`), 문자열을 실행 중에 조립한 import, 함수가 돌려준 클래스 같은
동적 경로는 못 잡는다. 그 몫은 실행 중 경계가 진다 — `TESTING` 이 아니면 경계 밖 생성
(`Adapter.__init__`)은 `AdapterOutsideBoundary` 로 거부되고, 경계 밖 인스턴스는 `override`(④·⑤)·
`resolve` 어디에도 들어가지 못한다.

어댑터 클래스: 검사하는 파일에서 `Adapter` 를 (간접으로라도) 상속한 클래스, 그리고 `slots.py` 의
`Slot(..., adapters={...})`·`slot.adapter(이름, "점.경로")` 이름표에 적힌 클래스(고객 어댑터).

  A001  어댑터 클래스 직접 호출 — `SolapiChannel(...)`·`solapi.SolapiChannel(...)`
  A002  어댑터 클래스 별칭 — `X = SolapiChannel`·`from … import SolapiChannel as X`·
        사전·목록에 담기(`{"sms": SolapiChannel}`·`[SolapiChannel]`)
  A003  우회로 얻기 — `functools.partial(어댑터, …)`·`getattr(m, "어댑터")`·
        `import_string("…어댑터")`·`importlib.import_module("어댑터 모듈")`
        상수로 조립한 이름(`"Solapi" + "Channel"`·f-문자열)·이름공간 사전
        (`vars(m)["어댑터"]`·`m.__dict__["어댑터"]`)도 같다
  A004  `slots.py` 의 어댑터 모듈 import — 이름표는 점 경로 문자열만
  A005  인스턴스의 클래스로 새로 만들기 — `type(x)(…)`·`x.__class__(…)`(x 가 어댑터인지 모르므로
        어디서나 잡는다; 어댑터가 아니면 줄 끝 allow)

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


def collect(
    trees: Sequence[tuple[Path, ast.Module]],
    walked: dict[Path, list[ast.AST]] | None = None,
) -> Known:
    """`walked` 는 파일별 `ast.walk` 결과(없으면 여기서 돈다)."""
    known = Known()
    bases: dict[str, tuple[str, set[str]]] = {}  # 클래스 → (모듈, 바탕 이름)
    for path, tree in trees:
        if exempt(path):  # 시험의 흉내 어댑터는 키트·고객 어댑터가 아니다
            continue
        module = module_name(path)
        for node in ast.walk(tree) if walked is None else walked[path]:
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
    """상수 문자열 — `+` 로 잇거나 상수만 든 f-문자열도 접는다."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = _const(node.left), _const(node.right)
        return None if left is None or right is None else left + right
    if isinstance(node, ast.JoinedStr):
        parts = [
            _const(v.value)
            if isinstance(v, ast.FormattedValue) and v.conversion == -1 and v.format_spec is None
            else _const(v)
            for v in node.values
            if isinstance(v, ast.expr)
        ]
        return None if None in parts else "".join(p for p in parts if p is not None)
    return None


def _namespace(node: ast.expr) -> bool:
    """`vars(m)`·`m.__dict__`·`globals()`·`locals()` — 이름으로 클래스를 꺼내는 사전."""
    if isinstance(node, ast.Attribute):
        return node.attr == "__dict__"
    if isinstance(node, ast.Call):
        return _call_name(node.func) in {"vars", "globals", "locals"}
    return False


def _own_class(func: ast.expr) -> bool:
    """`type(x)`·`x.__class__` — 인스턴스의 클래스."""
    if isinstance(func, ast.Attribute):
        return func.attr == "__class__"
    return (
        isinstance(func, ast.Call)
        and isinstance(func.func, ast.Name)
        and func.func.id == "type"
        and len(func.args) == 1
        and not func.keywords
    )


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


def check_tree(
    tree: ast.Module,
    path: str,
    known: Known,
    *,
    slots: bool,
    nodes: Iterable[ast.AST] | None = None,
) -> list[Violation]:
    """`nodes` 는 `ast.walk(tree)` 를 이미 돈 결과(없으면 여기서 돈다)."""
    found: list[Violation] = []

    def add(node: ast.AST, rule: str, message: str) -> None:
        found.append(Violation(path, getattr(node, "lineno", 0), rule, message))

    for node in ast.walk(tree) if nodes is None else nodes:
        if isinstance(node, ast.Call):
            name = _call_name(node.func)
            if _own_class(node.func):
                add(node, "A005", "인스턴스의 클래스로 새로 만든다 — slot.resolve 로")
            elif name in known.classes:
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
        elif isinstance(node, ast.Subscript) and _namespace(node.value):
            attr = _const(node.slice)
            if attr in known.classes:
                add(node, "A003", f"이름공간 사전으로 어댑터 {attr} 를 얻는다")
        elif isinstance(node, ast.Dict | ast.List | ast.Set):  # 튜플은 isinstance 묶음이라 뺀다
            items = node.values if isinstance(node, ast.Dict) else node.elts
            for item in items:
                if isinstance(item, ast.Name | ast.Attribute) and _ref_name(item) in known.classes:
                    add(item, "A002", f"어댑터 {_ref_name(item)} 를 사전·목록에 담는다")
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


Parsed = dict[Path, tuple[str, ast.Module]]  # 파일 → (원문, 구문 트리)


def parse_paths(paths: Iterable[Path]) -> Parsed:
    """검사할 파일을 읽고 구문 트리로 만든다. 같은 파일을 여러 번 훑는 쪽(시험)이 한 번 만들어
    `check_parsed` 에 나눠 준다."""
    sources = {p: p.read_text(encoding="utf-8") for p in python_files(paths)}
    return {p: (text, ast.parse(text, filename=str(p))) for p, text in sources.items()}


def check_parsed(parsed: Parsed) -> list[Violation]:
    trees = [(p, tree) for p, (_, tree) in parsed.items()]
    walked: dict[Path, list[ast.AST]] = {
        p: list(ast.walk(tree)) for p, tree in trees if not exempt(p)
    }
    known = collect([(p, t) for p, t in trees if p in walked], walked)
    violations: list[Violation] = []
    for path, nodes in walked.items():
        text, tree = parsed[path]
        lines = text.splitlines()
        found = check_tree(tree, str(path), known, slots=path.name == SLOTS_FILE, nodes=nodes)
        for violation in found:
            if not _ALLOW_REASON.search(lines[violation.line - 1]):
                violations.append(violation)
    return sorted(set(violations))


def check_paths(paths: Iterable[Path]) -> list[Violation]:
    return check_parsed(parse_paths(paths))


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
