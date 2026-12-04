"""시험이 시간에 기대지 못하게 막는 검사.

    python tools/check_test_time.py [저장소 루트]

  W001  고정 대기 — 파이썬 `time.sleep`·`asyncio.sleep`(`sleep(0)` 은 양보라 제외), 타입스크립트
        `waitForTimeout`·`waitForFunction`·`toPass`·`expect.poll`·`networkidle`·
        `setTimeout`·`setInterval`. 기다릴 사건(응답·요소·이벤트·장벽)을 기다린다.
  K001  현재 시각 직접 읽기 — `datetime.now`·`utcnow`·`today`·`date.today`·`time.time`·
        `timezone.now`, 타입스크립트 인자 없는 `new Date()`·`Date.now()`.
        파이썬은 `sandcorp_kit.core.clock.now()` 를 쓴다.

꼭 필요한 줄은 그 줄(여러 줄 호출은 그 안) 또는 바로 윗줄에 `wait-allow — <까닭>` ·
`clock-allow — <까닭>` 주석을 단다. 까닭이 없으면 예외가 아니다.
"""

from __future__ import annotations

import ast
import re
import sys
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path

_PY_ROOTS = ("django/tests", "django/example/tests", "django/conftest.py")
_TS_ROOTS = ("ui/test", "ui/visual", "ui/src", "django/example/web")
_SKIPPED = frozenset({"node_modules", "__pycache__", ".next", "dist", "test-results"})

_WAITS = frozenset({"time.sleep", "asyncio.sleep"})
_CLOCKS = frozenset(
    {
        "datetime.datetime.now",
        "datetime.datetime.utcnow",
        "datetime.datetime.today",
        "datetime.date.today",
        "django.utils.timezone.now",
        "time.time",
        "time.time_ns",
    }
)
# 금지 호출이 있을 수 없는 파일은 파싱하지 않는다(파싱이 검사 시간의 대부분이다). 별칭으로 들여도
# 원래 이름은 import 줄에 남는다.
_PY_MAYBE = re.compile(r"\b(?:sleep|now|utcnow|today|time_ns)\b|\btime\s*\(|from\s+time\s+import")
_TS_RULES = (
    (
        "W001",
        re.compile(
            r"\bwaitForTimeout\b|\bwaitForFunction\b|\btoPass\b|\bexpect\.poll\b|networkidle"
            r"|(?<![\w.])(?:window\.|globalThis\.)?set(?:Timeout|Interval)\s*\("
        ),
    ),
    ("K001", re.compile(r"\bnew Date\b(?!\s*\(\s*[^)\s])|\bDate\.now\s*\(")),
)
_MARKS = {"W001": "wait-allow", "K001": "clock-allow"}
_MESSAGES = {
    "W001": "고정 대기 — 기다릴 사건을 기다린다",
    "K001": "현재 시각 직접 읽기 — 주입한 시계를 쓴다",
}


@dataclass(frozen=True, order=True)
class Violation:
    path: str
    line: int
    rule: str

    def __str__(self) -> str:
        mark = _MARKS[self.rule]
        return f"{self.path}:{self.line}: {self.rule} {_MESSAGES[self.rule]}(예외: {mark} — 까닭)"


def _allowed(lines: Sequence[str], first: int, last: int, rule: str) -> bool:
    mark = re.compile(rf"{_MARKS[rule]}\s*[—-]\s*\S")
    # first·last 는 1부터 센 줄 번호. 바로 윗줄까지 본다.
    return any(mark.search(line) for line in lines[max(first - 2, 0) : last])


def _aliases(tree: ast.AST) -> dict[str, str]:
    found: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                name = alias.name if alias.asname else alias.name.split(".")[0]
                found[alias.asname or name] = name
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            for alias in node.names:
                found[alias.asname or alias.name] = f"{node.module}.{alias.name}"
    return found


def _qualified(node: ast.expr, aliases: dict[str, str]) -> str | None:
    if isinstance(node, ast.Name):
        return aliases.get(node.id)
    if isinstance(node, ast.Attribute):
        base = _qualified(node.value, aliases)
        return f"{base}.{node.attr}" if base else None
    return None


def check_python(path: str, text: str) -> Iterator[Violation]:
    if not _PY_MAYBE.search(text):
        return
    tree = ast.parse(text, filename=path)
    aliases = _aliases(tree)
    lines = text.splitlines()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = _qualified(node.func, aliases)
        if name in _CLOCKS:
            rule = "K001"
        elif name in _WAITS:
            first = node.args[0] if node.args else None
            if isinstance(first, ast.Constant) and first.value == 0:
                continue
            rule = "W001"
        else:
            continue
        if not _allowed(lines, node.lineno, node.end_lineno or node.lineno, rule):
            yield Violation(path, node.lineno, rule)


def check_typescript(path: str, text: str) -> Iterator[Violation]:
    lines = text.splitlines()
    for number, line in enumerate(lines, 1):
        if line.lstrip().startswith(("//", "*", "/*")):
            continue
        for rule, pattern in _TS_RULES:
            if pattern.search(line) and not _allowed(lines, number, number, rule):
                yield Violation(path, number, rule)


def _files(base: Path, suffixes: tuple[str, ...]) -> Iterator[Path]:
    if base.is_file():
        yield base
        return
    for path in sorted(base.rglob("*")):
        if path.suffix in suffixes and not _SKIPPED.intersection(path.relative_to(base).parts):
            yield path


def _is_ts_test(relative: str) -> bool:
    """앱 코드의 타이머는 보지 않는다 — 시험 파일과 시험 폴더의 지원 파일만."""
    if re.search(r"\.(test|spec)\.tsx?$", relative):
        return True
    return bool(re.match(r"ui/(test|visual)/|django/example/web/e2e[\w-]*/", relative))


def check_repository(root: Path) -> list[Violation]:
    found: list[Violation] = []
    for entry in _PY_ROOTS:
        for path in _files(root / entry, (".py",)):
            relative = path.relative_to(root).as_posix()
            found.extend(check_python(relative, path.read_text(encoding="utf-8")))
    for entry in _TS_ROOTS:
        for path in _files(root / entry, (".ts", ".tsx")):
            relative = path.relative_to(root).as_posix()
            if _is_ts_test(relative):
                found.extend(check_typescript(relative, path.read_text(encoding="utf-8")))
    return sorted(set(found))


def main(argv: Sequence[str]) -> int:
    root = Path(argv[0]) if argv else Path(__file__).resolve().parents[1]
    found = check_repository(root)
    for violation in found:
        print(violation)
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
