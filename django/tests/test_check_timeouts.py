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


def test_four_minutes_is_over_the_limit_for_every_job() -> None:
    """임시 4분 예외(#161·#192)는 없다 — 어느 작업도 4분을 받지 못한다."""
    for job in ("web", "vendor", "postgres", "ui"):
        text = f"jobs:\n  {job}:\n    timeout-minutes: 4\n    steps: []\n"
        assert _codes(text, "pr-check.yml") == [f"{job}:T003"]


def test_matrix_expressions_are_not_readable_limits() -> None:
    """칸별 값(`${{ matrix.db == '14' && 4 || 3 }}`)으로 예외를 만드는 길도 닫혔다."""
    text = (
        "jobs:\n  postgres:\n    timeout-minutes: ${{ matrix.db == '14' && 4 || 3 }}\n"
        "    steps: []\n"
    )
    assert _codes(text, "pr-check.yml") == ["postgres:T002"]


def test_the_exception_machinery_is_gone() -> None:
    assert not hasattr(check, "_EXCEPTIONS") and not hasattr(check, "EXCEPTION_LIMIT")


def test_four_space_indent_is_read() -> None:
    text = (
        "jobs:\n    a:\n        runs-on: x\n        steps: []\n    b:\n        timeout-minutes: 9\n"
    )
    assert _codes(text) == ["a:T001", "b:T003"]


def test_tab_free_two_level_flow_form_is_read() -> None:
    text = (
        "jobs:\n  a: {runs-on: x, timeout-minutes: 3}\n  b: {runs-on: x, timeout-minutes: 7}\n"
        "  c: {runs-on: x, name: 'y, z'}\n"
    )
    assert _codes(text) == ["b:T003", "c:T001"]


def test_multiline_flow_job_is_unreadable_not_passed() -> None:
    text = "jobs:\n  a: {runs-on: x,\n    timeout-minutes: 3}\n"
    assert _codes(text) == ["a:T004"]


def test_workflow_without_any_job_fails() -> None:
    assert _codes("on: push\n") == ["-:T000"]
    assert _codes("jobs:\n") == ["-:T000"]
    assert _codes("jobs: {}\n") == ["-:T000"]


def test_main_exits_nonzero_when_a_folder_file_has_no_jobs(tmp_path: Path) -> None:
    (tmp_path / "a.yml").write_text("on: push\n", encoding="utf-8")
    assert check.main([str(tmp_path)]) == 1
