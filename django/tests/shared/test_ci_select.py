"""PR 검사의 「바뀐 모듈만」 선택(`tools/ci_gate.py` `select_tests`·`module_graph`).

모듈 그래프는 코드의 import 에서 뽑는다 — 이 시험이 방향을 못 박는다: A 가 B 를 import 하면
B 가 바뀔 때 A 의 시험이 돈다(역방향), A 가 바뀐다고 B 의 시험이 도는 것이 아니다.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from tests.shared.test_ci_gate import ROOT, WORKFLOW, ci_gate

SRC = "django/src/sandcorp_kit"
TESTS = "django/tests"


def _kit(root: Path, **modules: str) -> Path:
    """`{모듈: 소스}` 로 작은 키트 트리와 시험 폴더를 만든다."""
    for name, source in modules.items():
        (root / SRC / name).mkdir(parents=True)
        (root / SRC / name / "x.py").write_text(source, encoding="utf-8")
        (root / TESTS / name).mkdir(parents=True)
    (root / TESTS / "shared").mkdir(parents=True)
    return root


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    return _kit(
        tmp_path,
        core="from sandcorp_kit.payments import a\nfrom sandcorp_kit.notify import b\n",
        payments="import sandcorp_kit.core.x\n",
        commerce="from sandcorp_kit.payments import service\nfrom sandcorp_kit.core.x import y\n",
        notify="from sandcorp_kit.core import x\n",
        sheets="from sandcorp_kit.core import x\n",
        documents="from sandcorp_kit.notify.x import send\n",
        storage="from sandcorp_kit.core import x\n",
        ai="from sandcorp_kit.core import x\n",
        mcp="from sandcorp_kit.ai import x\n",
        jobs="from sandcorp_kit.core import x\n",
    )


def _tests(root: Path, *paths: str) -> tuple[str, ...]:
    selected: tuple[str, ...] = ci_gate.select_tests(paths, root)
    return selected


# ── 그래프: import 에서 뽑는다 ────────────────────────────────────────────────


def test_graph_reads_import_forms_and_ignores_prose(tmp_path: Path) -> None:
    root = _kit(
        tmp_path,
        a="import sandcorp_kit.b\n",
        b="from sandcorp_kit.c import x\n",
        c="from sandcorp_kit import d\n",
        d="from ..e.x import y\n",
        e='PATH = "sandcorp_kit.f.hooks.run"\n',
        f='"""sandcorp_kit.a 를 설명하는 문장 sandcorp_kit.a.x"""\nfrom . import x\n',
    )
    graph = ci_gate.module_graph(root)

    assert graph["a"] == {"b"}
    assert graph["b"] == {"c"}
    assert graph["c"] == {"d"}
    assert graph["d"] == {"e"}
    assert graph["e"] == {"f"}
    assert graph["f"] == frozenset()  # 문서 문장·같은 모듈 import 는 간선이 아니다


def test_graph_of_the_real_repo_has_commerce_using_payments_not_the_reverse() -> None:
    graph = ci_gate.module_graph(ROOT)

    assert "payments" in graph["commerce"]
    assert "commerce" not in graph["payments"]
    assert set(graph) == {
        p.name for p in (ROOT / SRC).iterdir() if p.is_dir() and not p.name.startswith("_")
    }
    for module in graph:  # 시험 폴더가 모듈마다 있다 — 없으면 그 모듈의 시험이 선택되지 않는다
        assert (ROOT / TESTS / module).is_dir(), module


# ── 선택: 방향 ────────────────────────────────────────────────────────────────


def test_a_leaf_module_runs_only_itself_and_shared(tree: Path) -> None:
    assert _tests(tree, f"{SRC}/commerce/service.py") == ("tests/commerce", "tests/shared")


def test_the_module_a_changed_module_uses_is_not_selected(tree: Path) -> None:
    # commerce 가 payments 를 쓴다 — commerce 가 바뀌어도 payments 시험은 돌지 않는다
    assert "tests/payments" not in _tests(tree, f"{SRC}/commerce/service.py")


def test_users_of_a_changed_module_run_too(tree: Path) -> None:
    # payments 가 바뀌면 그것을 쓰는 commerce(와 바닥 층 core)의 시험도 돈다
    assert _tests(tree, f"{SRC}/payments/service.py") == (
        "tests/commerce",
        "tests/core",
        "tests/payments",
        "tests/shared",
    )


def test_users_are_followed_through_other_modules_but_not_through_core(tree: Path) -> None:
    # notify → documents (documents 가 notify 를 쓴다), core 는 더 넘기지 않는다
    assert _tests(tree, f"{SRC}/notify/send.py") == (
        "tests/core",
        "tests/documents",
        "tests/notify",
        "tests/shared",
    )
    # ai → mcp
    assert _tests(tree, f"{TESTS}/ai/test_x.py") == ("tests/ai", "tests/mcp", "tests/shared")


def test_two_modules_union_and_order_is_stable(tree: Path) -> None:
    assert _tests(tree, f"{SRC}/sheets/a.py", f"{TESTS}/commerce/test_a.py") == (
        "tests/commerce",
        "tests/sheets",
        "tests/shared",
    )


def test_docs_beside_a_module_do_not_force_full(tree: Path) -> None:
    assert _tests(tree, "docs/design.md", f"{SRC}/sheets/a.py") == ("tests/sheets", "tests/shared")


# ── 선택: 전체가 되는 경우 ────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "path",
    [
        f"{SRC}/core/models.py",  # 코어
        f"{TESTS}/core/test_core_ops.py",
        f"{SRC}/sheets/migrations/0002_x.py",  # 마이그레이션
        f"{SRC}/payments/migrations/0001_initial.py",
        f"{TESTS}/shared/test_ci_gate.py",  # 공용 시험
        f"{TESTS}/kit_testapp/models.py",
        f"{TESTS}/settings.py",
        f"{TESTS}/mcp_helpers.py",
        "django/conftest.py",
        "django/pyproject.toml",
        "django/uv.lock",
        "django/example/booking/models.py",
        f"{SRC}/__init__.py",
        f"{SRC}/unknown_module/x.py",
        "spec/vectors/auth/totp.json",
        "tools/ci_gate.py",
        ".github/workflows/pr-check.yml",
        "ui/package.json",
    ],
)
def test_common_or_unknown_paths_run_everything(tree: Path, path: str) -> None:
    assert _tests(tree, f"{SRC}/sheets/a.py", path) == ()
    assert _tests(tree, path) == ()


def test_more_than_half_of_the_modules_run_everything(tree: Path) -> None:
    # a 를 b·c·d 가 쓴다 — 다섯 중 넷이 걸린다
    tree_jobs = _kit(
        tree.parent / "wide",
        core="",
        a="from sandcorp_kit.core import x\n",
        b="from sandcorp_kit import a\n",
        c="from sandcorp_kit import a\n",
        d="from sandcorp_kit import a\n",
    )

    assert _tests(tree_jobs, f"{SRC}/a/x.py") == ()


def test_a_module_without_a_tests_folder_is_skipped(tree: Path) -> None:
    (tree / TESTS / "sheets").rmdir()

    assert _tests(tree, f"{SRC}/sheets/a.py") == ("tests/shared",)


# ── 계획: 사건·초안·출력 ──────────────────────────────────────────────────────

MODULE_ONLY = [f"{SRC}/commerce/service.py", f"{TESTS}/commerce/test_commerce_cart.py"]


def test_ready_pr_with_module_only_changes_gets_pytest_args() -> None:
    p = ci_gate.plan("pull_request", False, MODULE_ONLY)

    assert p.mode == "full"
    assert set(p.selected) == set(ci_gate.JOBS)  # 잡 수·행렬은 그대로
    assert p.outputs()["pytest_args"] == "tests/commerce tests/shared"
    assert len(json.loads(p.outputs()["postgres"])) == 3


def test_draft_pr_with_module_only_changes_gets_pytest_args_too() -> None:
    p = ci_gate.plan("pull_request", True, MODULE_ONLY)

    assert p.mode == "light"
    assert p.outputs()["pytest_args"] == "tests/commerce tests/shared"


@pytest.mark.parametrize("event", ["push", "workflow_dispatch", "release"])
def test_main_push_dispatch_and_release_always_run_everything(event: str) -> None:
    assert ci_gate.plan(event, False, MODULE_ONLY).outputs()["pytest_args"] == ""


def test_pr_with_a_common_path_runs_everything() -> None:
    p = ci_gate.plan("pull_request", False, [*MODULE_ONLY, "django/conftest.py"])

    assert p.outputs()["pytest_args"] == ""


def test_pr_pytest_args_are_real_folders() -> None:
    args = ci_gate.plan("pull_request", False, MODULE_ONLY).outputs()["pytest_args"].split()

    assert args and all((ROOT / "django" / a).is_dir() for a in args)
    assert all(re.fullmatch(r"tests/[a-z0-9_]+", a) for a in args)  # 셸에 그대로 넣어도 안전


# ── 배선: 워크플로·설정 ───────────────────────────────────────────────────────


def test_workflow_passes_the_selection_to_pytest_in_both_db_jobs() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")

    assert "pytest_args: ${{ steps.plan.outputs.pytest_args }}" in text
    for job, end in (("postgres", "mysql"), ("mysql", "extras")):
        block = text[text.index(f"\n  {job}:") : text.index(f"\n  {end}:")]
        assert block.count("needs.plan.outputs.pytest_args") == 1
        assert re.search(r"pytest\s+\$\{\{ needs\.plan\.outputs\.pytest_args \}\}", block)


def test_pytest_imports_by_path_so_equal_file_names_in_two_folders_do_not_clash() -> None:
    text = (ROOT / "django/pyproject.toml").read_text(encoding="utf-8")

    assert "--import-mode=importlib" in text
