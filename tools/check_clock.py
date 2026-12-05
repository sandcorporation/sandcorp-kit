"""시각·난수 직접 사용 AST 검사기 — ruff `TID251` 이 못 잡는 길(spec/modules/core.md 「시각」).

    python tools/check_clock.py <경로>...

ruff banned-api 는 이름만 본다. 인자가 있으면 정당한 변환(`localtime(값)`)이고 없으면 시스템 시각을
읽는 함수, 문자열로 꺼내는 모듈·속성은 여기서 잡는다.

  C001  인자 없는 `localtime()`·`localdate()`(django `timezone`)·`time.localtime()`·`time.gmtime()`·
        `time.ctime()`·`time.asctime()` — 시스템 시각. `sandcorp_kit.core.clock.now()` 를 쓴다.
  C002  `import_module("secrets"|"random"|"urllib.request"|"http.client"|…)`·`__import__(…)` —
        금지 모듈을 문자열로 들인다(바깥 HTTP·소켓은 관문 `core.outbound` 만).
  C003  `getattr(x, "now"|"uuid4"|…)` — 금지 속성을 문자열로 꺼낸다.

허용 자리는 `core/clock.py`·`core/ids.py`. 꼭 필요한 줄은 끝에 `# check_clock: allow — <까닭>`.
"""

from __future__ import annotations

import ast
import re
import sys
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path

_ALLOW_REASON = re.compile(r"check_clock: allow\s*[—-]\s*\S")
_ALLOWED_FILES = (("core", "clock.py"), ("core", "ids.py"))
_SYSTEM_TIME = frozenset({"localtime", "localdate", "gmtime", "ctime", "asctime"})
_IMPORTERS = frozenset({"import_module", "__import__"})
_BANNED_MODULES = frozenset({"secrets", "random"})
# 바깥 HTTP·소켓 — 관문 `core.outbound` 밖에서 문자열로 들이지 않는다(design.md §4 M0.2 ③).
_BANNED_NETWORK = frozenset(
    {"urllib.request", "http.client", "httpx", "requests", "urllib3", "socket"}
)
_BANNED_ATTRS = frozenset(
    {
        "now",
        "utcnow",
        "today",
        "time",
        "time_ns",
        "uuid1",
        "uuid4",
        "urandom",
        "get_random_string",
        *_SYSTEM_TIME,
    }
)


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
        for path in (
            [root]
            if root.is_file()
            else sorted(p for p in root.rglob("*.py") if "node_modules" not in p.parts)
        ):
            if path.parts[-2:] not in _ALLOWED_FILES:
                yield path


def _call_name(func: ast.expr) -> str | None:
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return None


def _constant(node: ast.expr | None) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def check_tree(tree: ast.Module, path: str) -> list[Violation]:
    found: list[Violation] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = _call_name(node.func)
        line = node.lineno
        if name in _SYSTEM_TIME and not node.args and not node.keywords:
            found.append(Violation(path, line, "C001", f"인자 없는 {name}() — clock.now() 를 쓴다"))
        elif name in _IMPORTERS:
            module = _constant(node.args[0] if node.args else None)
            if module is not None and (
                module.split(".")[0] in _BANNED_MODULES
                or any(module == m or module.startswith(f"{m}.") for m in _BANNED_NETWORK)
            ):
                found.append(Violation(path, line, "C002", f"{module!r} 를 문자열로 들인다"))
        elif name == "getattr":
            attr = _constant(node.args[1] if len(node.args) > 1 else None)
            if attr in _BANNED_ATTRS:
                found.append(Violation(path, line, "C003", f"{attr!r} 를 문자열로 꺼낸다"))
    return found


def parse_paths(paths: Iterable[Path]) -> dict[Path, tuple[str, ast.Module]]:
    """파일 원문·구문 트리 — 시험이 세션에 한 번 읽어 검사끼리 나눠 쓴다(`check_parsed`)."""
    sources = {path: path.read_text(encoding="utf-8") for path in python_files(paths)}
    return {path: (text, ast.parse(text, filename=str(path))) for path, text in sources.items()}


def check_parsed(parsed: dict[Path, tuple[str, ast.Module]]) -> list[Violation]:
    violations: list[Violation] = []
    for path, (text, tree) in parsed.items():
        if path.parts[-2:] in _ALLOWED_FILES:
            continue
        lines = text.splitlines()
        for violation in check_tree(tree, str(path)):
            if not _ALLOW_REASON.search(lines[violation.line - 1]):
                violations.append(violation)
    return sorted(violations)


def check_paths(paths: Iterable[Path]) -> list[Violation]:
    return check_parsed(parse_paths(paths))


def main(argv: Sequence[str]) -> int:
    if not argv:
        print("사용: check_clock.py <경로>...", file=sys.stderr)
        return 2
    violations = check_paths(Path(a) for a in argv)
    for violation in violations:
        print(violation)
    if violations:
        print(f"시각·난수 규칙 위반 {len(violations)}건", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
