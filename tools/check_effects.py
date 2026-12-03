"""구독자 효과 정적 검사(spec/modules/core.md 「구독」 — 효과 입구 가드의 보조).

    python tools/check_effects.py <경로>...

막는 것은 실행 중 표지(`core.effects.guard_effect`)가 한다. 이 검사기는 그 표지를 비켜 가는 길과
구독자 파일의 어댑터 import 를 미리 잡는다.

  F001  `get_connection(backend=…)`·`get_connection("…")` — 메일 백엔드 지정. 허용 메일 연결은
        기본 연결(`GuardedBackend`) 하나다(`smtplib.SMTP`·`SMTP_SSL` 은 ruff banned-api).
  F002  `subscribers.py` 의 효과 모듈 import — 전송기 `core.outbound`·알림 채널·AI 제공자·메일·
        바깥 HTTP·소켓. 구독자는 DB 쓰기와 `follow_up` 만 한다.

꼭 필요한 줄은 끝에 `# check_effects: allow — <까닭>`.
"""

from __future__ import annotations

import ast
import re
import sys
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path

_ALLOW_REASON = re.compile(r"check_effects: allow\s*[—-]\s*\S")
SUBSCRIBER_FILE = "subscribers.py"
# 구독자 파일이 들이지 않는 모듈(그 아래 모듈 포함)
EFFECT_MODULES = (
    "sandcorp_kit.core.outbound",
    "sandcorp_kit.core.mail",
    "sandcorp_kit.notify.channels",
    "sandcorp_kit.notify.solapi",
    "sandcorp_kit.notify.slots",
    "sandcorp_kit.notify.smtp",
    "sandcorp_kit.ai.providers",
    "sandcorp_kit.ai.slots",
    "django.core.mail",
    "smtplib",
    "urllib.request",
    "http.client",
    "httpx",
    "requests",
    "urllib3",
    "socket",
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
        if root.is_file():
            yield root
        else:
            yield from sorted(p for p in root.rglob("*.py") if "node_modules" not in p.parts)


def _is_effect_module(module: str) -> bool:
    return any(module == m or module.startswith(f"{m}.") for m in EFFECT_MODULES)


def _imported(node: ast.Import | ast.ImportFrom) -> Iterator[str]:
    if isinstance(node, ast.Import):
        for alias in node.names:
            yield alias.name
        return
    if node.level or node.module is None:  # 상대 import — 같은 앱 안
        return
    yield node.module
    for alias in node.names:  # `from sandcorp_kit.notify import channels`
        yield f"{node.module}.{alias.name}"


def _call_name(func: ast.expr) -> str | None:
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return None


def check_tree(tree: ast.Module, path: str, *, subscribers: bool) -> list[Violation]:
    found: list[Violation] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and _call_name(node.func) == "get_connection":
            if node.args or any(k.arg == "backend" for k in node.keywords):
                found.append(
                    Violation(path, node.lineno, "F001", "get_connection 백엔드 지정 — 기본 연결만")
                )
        elif subscribers and isinstance(node, ast.Import | ast.ImportFrom):
            bad = next((m for m in _imported(node) if _is_effect_module(m)), None)
            if bad is not None:
                found.append(
                    Violation(path, node.lineno, "F002", f"구독자 파일이 효과 모듈 {bad} 를 들인다")
                )
    return found


def check_paths(paths: Iterable[Path]) -> list[Violation]:
    violations: list[Violation] = []
    for path in python_files(paths):
        text = path.read_text(encoding="utf-8")
        subscribers = path.name == SUBSCRIBER_FILE
        # 규칙은 get_connection 호출(F001)과 구독자 파일의 import(F002)뿐이다 — 해당 없는 파일은
        # 구문 분석을 건너뛴다(저장소 전체 파일을 다 파싱하면 CPU 가 시험 한도에 닿는다).
        if not subscribers and "get_connection" not in text:
            continue
        lines = text.splitlines()
        tree = ast.parse(text, filename=str(path))
        for violation in check_tree(tree, str(path), subscribers=subscribers):
            if not _ALLOW_REASON.search(lines[violation.line - 1]):
                violations.append(violation)
    return sorted(violations)


def main(argv: Sequence[str]) -> int:
    if not argv:
        print("사용: check_effects.py <경로>...", file=sys.stderr)
        return 2
    violations = check_paths(Path(a) for a in argv)
    for violation in violations:
        print(violation)
    if violations:
        print(f"구독자 효과 규칙 위반 {len(violations)}건", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
