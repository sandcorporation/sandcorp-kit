"""서비스 클라이언트 행의 「유일한 입구」 AST 검사기(auth.md 「서비스 클라이언트 관리」).

    python tools/check_clients.py <경로>...

`FederatedClient`·`ClientRoleAssignment` 행은 `sandcorp_kit.auth.clients` 의 서비스 함수만 만들고
고친다 — 주체 검사·감사·멱등이 거기에 있다. 그 밖에서 쓰면 실패한다.

  K001  두 모델의 쓰기 — `.objects.create/get_or_create/update_or_create/update/delete/
        bulk_create/bulk_update(…)`·쿼리셋 `.update()`·`.delete()`, 그 모델로 만든(생성자·`get`·
        `first`·`for` 반복) 변수의 `.save()`·`.delete()`.

허용 자리: `auth/clients.py`·마이그레이션(`migrations/`)·시험(`tests/` 와 `test_*.py`).
꼭 필요한 줄은 끝에 `# check_clients: allow — <까닭>`.

한계: 변수 추적은 한 모듈 안의 대입·`for` 대상뿐이다(함수 인자로 받은 행은 모른다).
"""

from __future__ import annotations

import ast
import re
import sys
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path

_ALLOW_REASON = re.compile(r"check_clients: allow\s*[—-]\s*\S")
MODELS = frozenset({"FederatedClient", "ClientRoleAssignment"})
_WRITES = frozenset(
    {
        "create",
        "get_or_create",
        "update_or_create",
        "update",
        "delete",
        "bulk_create",
        "bulk_update",
        "save",
    }
)
_ALLOWED_FILES = (("auth", "clients.py"),)
_ALLOWED_DIRS = frozenset({"migrations", "tests"})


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
            if not _allowed_place(path):
                yield path


def _allowed_place(path: Path) -> bool:
    if path.parts[-2:] in _ALLOWED_FILES or path.name.startswith("test_"):
        return True
    return bool(_ALLOWED_DIRS & set(path.parts[:-1]))


def _root(node: ast.expr) -> str | None:
    """`A.objects.filter(…).first()` 사슬의 맨 앞 이름(`m.A.objects` 면 모델 이름 `A`)."""
    while True:
        if isinstance(node, ast.Name):
            return node.id
        if isinstance(node, ast.Attribute):
            if node.attr in MODELS:
                return node.attr
            node = node.value
        elif isinstance(node, ast.Call):
            node = node.func
        elif isinstance(node, ast.Subscript):
            node = node.value
        else:
            return None


def _targets(target: ast.expr) -> Iterator[str]:
    if isinstance(target, ast.Name):
        yield target.id
    elif isinstance(target, (ast.Tuple, ast.List)):
        for item in target.elts:
            yield from _targets(item)


def _row_names(tree: ast.Module) -> set[str]:
    """두 모델에서 나온 값을 받는 변수 이름(모듈 전체에서 이름만 본다 — 느슨하게)."""
    names: set[str] = set()
    for node in ast.walk(tree):
        source: ast.expr | None
        targets: Sequence[ast.expr]
        if isinstance(node, ast.Assign):
            source, targets = node.value, node.targets
        elif isinstance(node, ast.AnnAssign):
            source, targets = node.value, [node.target]
        elif isinstance(node, (ast.For, ast.AsyncFor)):
            source, targets = node.iter, [node.target]
        else:
            continue
        if source is not None and _root(source) in MODELS:
            for target in targets:
                names.update(_targets(target))
    return names


def check_tree(tree: ast.Module, path: str) -> list[Violation]:
    rows = _row_names(tree)
    found: list[Violation] = []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
            continue
        if node.func.attr not in _WRITES:
            continue
        root = _root(node.func.value)
        if root in MODELS or (root in rows and node.func.attr in ("save", "delete")):
            found.append(
                Violation(
                    path,
                    node.lineno,
                    "K001",
                    f"{root} 를 .{node.func.attr}() 로 쓴다 — auth.clients 의 서비스 함수를 쓴다",
                )
            )
    return found


def parse_paths(paths: Iterable[Path]) -> dict[Path, tuple[str, ast.Module]]:
    """파일 원문·구문 트리 — 시험이 세션에 한 번 읽어 검사끼리 나눠 쓴다(`check_parsed`)."""
    sources = {path: path.read_text(encoding="utf-8") for path in python_files(paths)}
    return {path: (text, ast.parse(text, filename=str(path))) for path, text in sources.items()}


def check_parsed(parsed: dict[Path, tuple[str, ast.Module]]) -> list[Violation]:
    violations: list[Violation] = []
    for path, (text, tree) in parsed.items():
        if _allowed_place(path):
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
        print("사용: check_clients.py <경로>...", file=sys.stderr)
        return 2
    violations = check_paths(Path(a) for a in argv)
    for violation in violations:
        print(violation)
    if violations:
        print(f"서비스 클라이언트 입구 규칙 위반 {len(violations)}건", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
