"""`tools/check_timeouts.py` — 워크플로의 모든 작업이 3분 이하의 `timeout-minutes` 를 가진다(#151).

`django/tests/` 는 납품 묶음에 들지 않는다: `tools/` 를 읽는 시험은 `example/tests/` 에 두지 않는다.
"""

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

ROOT = Path(__file__).resolve().parents[2]


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "check_timeouts", ROOT / "tools" / "check_timeouts.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclass 가 모듈을 찾는다
    spec.loader.exec_module(module)
    return module


check = _load()


def _codes(text: str, file: str = "x.yml") -> list[str]:
    return [f"{v.job}:{v.code}" for v in check.check_text(file, text)]


def test_every_real_workflow_job_has_a_timeout_within_limit() -> None:
    assert [str(v) for v in check.check_dir(ROOT / ".github" / "workflows")] == []


def test_job_without_timeout_is_flagged() -> None:
    text = "on: push\njobs:\n  a:\n    runs-on: ubuntu-24.04\n    steps:\n      - run: x\n"
    assert _codes(text) == ["a:T001"]


def test_job_over_limit_is_flagged_and_limit_is_inclusive() -> None:
    text = (
        "jobs:\n  a:\n    timeout-minutes: 4\n    steps: []\n"
        "  b:\n    timeout-minutes: 3\n    steps: []\n"
    )
    assert _codes(text) == ["a:T003"]


def test_expression_timeout_is_flagged() -> None:
    text = "jobs:\n  a:\n    timeout-minutes: ${{ matrix.t }}\n    steps: []\n"
    assert _codes(text) == ["a:T002"]


def test_step_level_timeout_does_not_count_for_the_job() -> None:
    text = "jobs:\n  a:\n    runs-on: x\n    steps:\n      - run: y\n        timeout-minutes: 1\n"
    assert _codes(text) == ["a:T001"]


def test_reusable_workflow_call_is_skipped() -> None:
    text = "jobs:\n  a:\n    uses: ./.github/workflows/other.yml\n"
    assert _codes(text) == []


def test_job_after_top_level_key_and_comment_lines_are_read() -> None:
    text = (
        "jobs:\n  # 설명\n  a:   # 곁주석\n    timeout-minutes: 3  # 3분\n    steps: []\n"
        "  b:\n    steps: []\nconcurrency:\n  group: g\n"
    )
    assert _codes(text) == ["b:T001"]


def test_release_workflow_has_its_own_limit() -> None:
    text = "jobs:\n  a:\n    timeout-minutes: 15\n    steps: []\n"
    assert _codes(text, "release.yml") == []
    assert _codes(text, "pr-check.yml") == ["a:T003"]


_CELL = (
    "jobs:\n  postgres:\n    timeout-minutes: ${{ matrix.db == '%s' && %d || %d }}\n    steps: []\n"
)


def test_exception_cell_gets_four_minutes() -> None:
    assert _codes(_CELL % ("14", 4, 3), "pr-check.yml") == []


def test_cell_outside_exceptions_cannot_get_four_minutes() -> None:
    assert _codes(_CELL % ("16", 4, 3), "pr-check.yml") == ["postgres:T003"]


def test_exception_cell_cannot_get_five_minutes() -> None:
    assert _codes(_CELL % ("14", 5, 3), "pr-check.yml") == ["postgres:T003"]


def test_other_cells_stay_at_three_minutes() -> None:
    assert _codes(_CELL % ("14", 4, 4), "pr-check.yml") == ["postgres:T003"]


def test_whole_job_exception_allows_four_but_not_five() -> None:
    four = "jobs:\n  web:\n    timeout-minutes: 4\n    steps: []\n"
    five = "jobs:\n  web:\n    timeout-minutes: 5\n    steps: []\n"
    assert _codes(four, "pr-check.yml") == []
    assert _codes(five, "pr-check.yml") == ["web:T003"]
    assert _codes(four.replace("web", "ui"), "pr-check.yml") == ["ui:T003"]


def test_matrix_job_is_not_exempt_as_a_whole() -> None:
    text = "jobs:\n  postgres:\n    timeout-minutes: 4\n    steps: []\n"
    assert _codes(text, "pr-check.yml") == ["postgres:T003"]
