"""`tools/check_timeouts.py` — 워크플로의 모든 작업이 3분 이하의 `timeout-minutes` 를 가진다(#151).

`django/tests/` 는 납품 묶음에 들지 않는다: `tools/` 를 읽는 시험은 `example/tests/` 에 두지 않는다.
"""

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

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


@pytest.fixture
def one_exception(monkeypatch: pytest.MonkeyPatch) -> None:
    """예외 목록이 비어 있어(#161 끝) 예외 꼴을 보는 시험은 목록에 칸 하나를 채워 본다."""
    monkeypatch.setattr(check, "_EXCEPTIONS", frozenset({("pr-check.yml", "postgres", "db=16")}))


def test_exception_list_is_whole_jobs_only_and_no_cell_gets_four_minutes() -> None:
    assert {
        ("pr-check.yml", "vendor", ""),
        ("pr-check.yml", "postgres", ""),
        ("pr-check.yml", "mysql", ""),
    } == check._EXCEPTIONS
    for db in ("15", "16", "17"):
        # 작업 전체 예외라 칸 식(matrix 조건)은 4 를 받지 못한다 — 숫자 4 한 줄만 허용.
        assert _codes(_CELL % (db, 4, 3), "pr-check.yml") == ["postgres:T003"]


def test_db_jobs_have_a_temporary_four_minute_exception() -> None:
    """PG·MySQL 칸의 임시 4분 예외(#253) — 5분은 안 되고, 다른 작업은 그대로 3분."""
    for job in ("postgres", "mysql"):
        four = f"jobs:\n  {job}:\n    timeout-minutes: 4\n    steps: []\n"
        assert _codes(four, "pr-check.yml") == []
        assert _codes(four.replace("4", "5"), "pr-check.yml") == [f"{job}:T003"]
    other = "jobs:\n  extras:\n    timeout-minutes: 4\n    steps: []\n"
    assert _codes(other, "pr-check.yml") == ["extras:T003"]


@pytest.mark.usefixtures("one_exception")
def test_exception_cell_gets_four_minutes() -> None:
    assert _codes(_CELL % ("16", 4, 3), "pr-check.yml") == []


@pytest.mark.usefixtures("one_exception")
def test_cell_outside_exceptions_cannot_get_four_minutes() -> None:
    assert _codes(_CELL % ("15", 4, 3), "pr-check.yml") == ["postgres:T003"]


def test_chained_exception_cells_get_four_minutes_each(monkeypatch: pytest.MonkeyPatch) -> None:
    """예외 칸이 여럿이면 이어 쓴 칸마다 4분이다(예외가 없는 지금은 목록을 채워 본다)."""
    cells = {("pr-check.yml", "postgres", f"db={db}") for db in ("16", "17")}
    monkeypatch.setattr(check, "_EXCEPTIONS", frozenset(cells))
    chain = (
        "jobs:\n  postgres:\n    timeout-minutes: "
        "${{ matrix.db == '16' && 4 || matrix.db == '17' && 4 || 3 }}\n"
        "    steps: []\n"
    )
    assert _codes(chain, "pr-check.yml") == []
    assert _codes(chain.replace("'17'", "'15'"), "pr-check.yml") == ["postgres:T003"]
    assert _codes(chain.replace("|| 3", "|| 4"), "pr-check.yml") == ["postgres:T003"]


@pytest.mark.usefixtures("one_exception")
def test_exception_cell_cannot_get_five_minutes() -> None:
    assert _codes(_CELL % ("16", 5, 3), "pr-check.yml") == ["postgres:T003"]


@pytest.mark.usefixtures("one_exception")
def test_other_cells_stay_at_three_minutes() -> None:
    assert _codes(_CELL % ("16", 4, 4), "pr-check.yml") == ["postgres:T003"]


def test_vendor_job_has_a_temporary_four_minute_exception() -> None:
    """납품 묶음의 임시 4분 예외(#241) — 5분은 안 된다."""
    four = "jobs:\n  vendor:\n    timeout-minutes: 4\n    steps: []\n"
    assert _codes(four, "pr-check.yml") == []
    assert _codes(four.replace("4", "5"), "pr-check.yml") == ["vendor:T003"]


def test_whole_job_exception_allows_four_but_not_five(monkeypatch: pytest.MonkeyPatch) -> None:
    """작업 전체 예외의 꼴(예외 목록에 작업이 있을 때) — 지금은 목록이 비어 목록을 채워 본다."""
    monkeypatch.setattr(check, "_EXCEPTIONS", frozenset({("pr-check.yml", "vendor", "")}))
    four = "jobs:\n  vendor:\n    timeout-minutes: 4\n    steps: []\n"
    five = four.replace("4", "5")
    assert _codes(four, "pr-check.yml") == []
    assert _codes(five, "pr-check.yml") == ["vendor:T003"]
    assert _codes(four.replace("vendor", "ui"), "pr-check.yml") == ["ui:T003"]


def test_web_job_lost_its_exception() -> None:
    """데모 웹의 임시 4분 예외는 뺐다(#192) — 3분 한도."""
    four = "jobs:\n  web:\n    timeout-minutes: 4\n    steps: []\n"
    assert _codes(four, "pr-check.yml") == ["web:T003"]
    assert _codes(four.replace("4", "3"), "pr-check.yml") == []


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


def test_exceptions_can_only_shrink() -> None:
    """임시 4분 예외(#161)는 빼는 것만 된다 — 더하려면 이 시험의 목록을 고쳐야 하니 리뷰에 걸린다.
    목록에 한 줄 더하고 워크플로를 4 로 바꾸면 검사(`check_timeouts.py`)만으로는 통과한다."""
    allowed: set[tuple[str, str, str]] = {
        ("pr-check.yml", "vendor", ""),
        ("pr-check.yml", "postgres", ""),
        ("pr-check.yml", "mysql", ""),
    }
    assert set(check._EXCEPTIONS) <= allowed
