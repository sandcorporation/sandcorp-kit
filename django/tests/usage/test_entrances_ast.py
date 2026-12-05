"""입구 표(spec/modules/usage.md 「입구」) — LLM 제공자를 부르는 길은 `ai/service.py` 한 곳.

제공자 `complete` 를 부르는 곳이 늘면 그 길에도 `usage.reserve`·`settle` 이 있어야 한다
(입구 표 「ai 호출」). 키트 소스를 AST 로 훑어 속성 호출 `X.complete(...)` 가 허용 목록 밖에
더 없음을 지킨다. 새 호출이 생기면 이 시험이 실패하니 입구 표와 시험에 먼저 더하거나, 제공자
호출이 아니면 아래 목록에 까닭과 함께 더한다.
"""

from __future__ import annotations

import ast
from pathlib import Path

import sandcorp_kit

ROOT = Path(sandcorp_kit.__file__).resolve().parent

# 제공자 호출이 아닌 `complete` — (파일, 받는 쪽 식) → 까닭
OTHER = {
    ("payments/service.py", "gateway"): "결제 완료 확정(PG 게이트웨이)",
    ("payments/http.py", "service"): "결제 완료 HTTP 입구",
    ("storage/http.py", "service"): "업로드 완료 HTTP 입구",
}
PROVIDER_CALLS = {("ai/service.py", "model")}


def _complete_calls() -> set[tuple[str, str]]:
    found: set[tuple[str, str]] = set()
    for path in ROOT.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "complete"
            ):
                found.add((path.relative_to(ROOT).as_posix(), ast.unparse(node.func.value)))
    return found


def test_only_ai_service_calls_a_provider_complete() -> None:
    assert _complete_calls() - set(OTHER) == PROVIDER_CALLS


def test_the_provider_call_sits_between_reserve_and_settle() -> None:
    """`ai/service.py` 의 `complete` 앞에 `reserve`, 뒤에 `settle` 이 같은 함수 안에 있다."""
    source = (ROOT / "ai/service.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    for func in (n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)):
        calls = [
            (n.lineno, n.func.attr)
            for n in ast.walk(func)
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
        ]
        lines = {name: [line for line, got in calls if got == name] for name in ("complete",)}
        if not lines["complete"]:
            continue
        reserve = [line for line, name in calls if name == "reserve"]
        settle = [line for line, name in calls if name == "settle"]
        assert reserve and min(reserve) < lines["complete"][0], func.name
        assert settle and max(settle) > lines["complete"][0], func.name
