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


@pytest.fixture(scope="module", autouse=True)
def _warm_parse_cache() -> None:
    """실제 저장소 소스를 처음 읽는 비용(파싱 캐시)은 시험 본문 밖에서 치른다."""
    ci_gate.select_tests([f"{SRC}/commerce/x.py"], ROOT)
    ci_gate.select_tests(["django/example/booking/models.py"], ROOT)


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
    assert _tests(tree, "docs/notes.md", f"{SRC}/sheets/a.py") == ("tests/sheets", "tests/shared")


def test_a_module_migration_selects_that_module_and_its_users_only(tree: Path) -> None:
    (tree / SRC / "sheets" / "migrations").mkdir()
    (tree / SRC / "sheets" / "migrations" / "0002_x.py").write_text(
        'dependencies = [("kit_core", "0001_initial")]\n', encoding="utf-8"
    )

    assert _tests(tree, f"{SRC}/sheets/migrations/0002_x.py") == ("tests/sheets", "tests/shared")


def test_a_migration_that_names_another_module_makes_that_module_a_user(tree: Path) -> None:
    (tree / SRC / "documents" / "migrations").mkdir()
    (tree / SRC / "documents" / "migrations" / "0001_initial.py").write_text(
        'dependencies = [("kit_storage", "0001_initial")]\n', encoding="utf-8"
    )

    assert ci_gate.module_graph(tree)["documents"] >= {"storage"}
    assert _tests(tree, f"{SRC}/storage/models.py") == (
        "tests/documents",
        "tests/storage",
        "tests/shared",
    )


def test_the_changelog_alone_does_not_force_everything(tree: Path) -> None:
    assert _tests(tree, "django/CHANGELOG.md", f"{SRC}/sheets/a.py") == (
        "tests/sheets",
        "tests/shared",
    )


# ── 선택: 전체가 되는 경우 ────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "path",
    [
        f"{SRC}/core/models.py",  # 코어
        f"{TESTS}/core/test_core_ops.py",
        f"{SRC}/core/migrations/0002_x.py",  # 코어 마이그레이션
        f"{TESTS}/shared/test_ci_gate.py",  # 공용 시험
        f"{TESTS}/kit_testapp/models.py",
        f"{TESTS}/settings.py",
        f"{TESTS}/mcp_helpers.py",
        "django/conftest.py",
        "django/pyproject.toml",
        "django/uv.lock",
        "django/example/web/app/page.tsx",  # 데모 프런트(npm)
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
    assert p.outputs()["pytest_args"].split()[:: len(p.outputs()["pytest_args"].split()) - 1] == [
        "tests/commerce",
        "tests/shared",
    ]  # 처음은 시험 폴더, 끝은 shared — 사이는 데모 시나리오 파일
    assert len(json.loads(p.outputs()["postgres"])) == 3


def test_draft_pr_with_module_only_changes_gets_pytest_args_too() -> None:
    p = ci_gate.plan("pull_request", True, MODULE_ONLY)

    assert p.mode == "light"
    assert p.outputs()["pytest_args"].startswith("tests/commerce ")


@pytest.mark.parametrize("event", ["push", "workflow_dispatch", "release"])
def test_main_push_dispatch_and_release_always_run_everything(event: str) -> None:
    assert ci_gate.plan(event, False, MODULE_ONLY).outputs()["pytest_args"] == ""


def test_pr_with_a_common_path_runs_everything() -> None:
    p = ci_gate.plan("pull_request", False, [*MODULE_ONLY, "django/conftest.py"])

    assert p.outputs()["pytest_args"] == ""


def test_pr_pytest_args_are_real_folders() -> None:
    args = ci_gate.plan("pull_request", False, MODULE_ONLY).outputs()["pytest_args"].split()

    assert args and all((ROOT / "django" / a).exists() for a in args)
    # 셸에 그대로 넣어도 안전: 시험 폴더·키트 시험 파일·데모 시나리오
    assert all(
        re.fullmatch(
            r"tests/[a-z0-9_]+|tests/[a-z0-9_]+/test_[a-z0-9_]+\.py|example/tests(/test_[a-z0-9_]+\.py)?",
            a,
        )
        for a in args
    )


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


# ── 데모 시나리오(example/tests)도 같은 표로 ──────────────────────────────────

EXAMPLE = "django/example"
SCENARIOS = f"{EXAMPLE}/tests"


def _example(root: Path, files: dict[str, str]) -> Path:
    """`{django/ 기준 경로: 소스}` 를 쓴다."""
    for rel, source in files.items():
        target = root / "django" / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(source, encoding="utf-8")
    return root


@pytest.fixture
def demo(tree: Path) -> Path:
    return _example(
        tree,
        {
            # 시험이 키트 모듈을 곧바로 쓴다
            "example/tests/test_direct.py": "from sandcorp_kit.sheets.x import a\n",
            # example 앱 코드를 거친다: 시험 → booking.models → payments
            "example/tests/test_via_app.py": "from booking.models import Booking\n",
            "example/booking/__init__.py": "",
            "example/booking/models.py": "from . import helpers\n",
            "example/booking/helpers.py": "from sandcorp_kit.payments import service\n",
            # 시험 도우미(tests/*.py)를 거친다: 시험 → tests.people → notify
            "example/tests/test_via_helper.py": "from tests.people import member\n",
            "tests/people.py": "import sandcorp_kit.notify.x\n",
            # 문자열로 부르는 관리 명령을 거친다: demo_seed → booking → storage
            "example/tests/test_seed.py": 'call_command("demo_seed")\n',
            "example/booking/management/commands/demo_seed.py": (
                "from sandcorp_kit.storage import x\n"
            ),
            # 키트 시험 중 example 앱을 import 하는 것: 앱 코드를 거쳐 payments 에 닿는다
            "tests/documents/test_app.py": "from booking.models import Booking\n",
            # 문자열로 부르는 시드를 거치는 키트 시험
            "tests/mcp/test_seeded.py": 'call_command("demo_seed")\n',
            # example 앱을 import 하지 않는 키트 시험(권한 이름이 앱 패키지 이름을 닮았을 뿐)
            "tests/documents/test_plain.py": (
                'from sandcorp_kit.documents import x\nS = "booking.read"\n'
            ),
            # 코어만 닿는 시험
            "example/tests/test_core_only.py": "from sandcorp_kit.core.models import M\n",
            # 설정·URL 은 따라가지 않는다(모든 모듈이 늘어서 있다)
            "example/tests/test_config.py": "from config import settings\n",
            "example/config/settings.py": "from sandcorp_kit import ai, sheets, storage\n",
        },
    )


def _scenarios(root: Path, *paths: str) -> list[str]:
    return [a for a in _tests(root, *paths) if a.startswith("example/")]


def test_scenario_reaching_the_changed_module_directly_runs(demo: Path) -> None:
    assert _scenarios(demo, f"{SRC}/sheets/a.py") == ["example/tests/test_direct.py"]


def test_scenario_reaching_it_through_example_app_code_runs(demo: Path) -> None:
    # payments 는 booking 이 쓴다 — 시험은 booking 만 import 한다
    assert "example/tests/test_via_app.py" in _scenarios(demo, f"{SRC}/payments/service.py")


def test_scenario_reaching_it_through_a_test_helper_runs(demo: Path) -> None:
    assert _scenarios(demo, f"{SRC}/notify/send.py") == ["example/tests/test_via_helper.py"]


def test_scenario_reaching_it_through_a_management_command_runs(demo: Path) -> None:
    assert _scenarios(demo, f"{SRC}/storage/a.py") == ["example/tests/test_seed.py"]


def test_scenario_follows_users_of_the_changed_module(demo: Path) -> None:
    # payments 를 commerce 가 쓴다 — payments 만 바뀌어도 payments 를 쓰는 시험이 돈다(역방향)
    found = _scenarios(demo, f"{TESTS}/payments/test_a.py")

    assert found == ["example/tests/test_via_app.py"]
    assert _tests(demo, f"{TESTS}/payments/test_a.py")[-1] == "tests/shared"


def test_unrelated_module_selects_no_scenario(demo: Path) -> None:
    assert _scenarios(demo, f"{SRC}/documents/a.py") == []
    assert _scenarios(demo, f"{SRC}/mcp/a.py") == []


def test_core_is_not_a_reason_to_pick_a_scenario(demo: Path) -> None:
    # payments 가 바뀌면 그것을 쓰는 core 의 시험 폴더는 돈다. core 만 쓰는 데모 시험은 아니다
    assert "tests/core" in _tests(demo, f"{SRC}/payments/service.py")
    assert "example/tests/test_core_only.py" not in _scenarios(demo, f"{SRC}/payments/service.py")


def test_config_is_not_traced(demo: Path) -> None:
    assert "example/tests/test_config.py" not in _scenarios(demo, f"{SRC}/ai/a.py")


EXAMPLE_ONLY = (
    "tests/documents/test_app.py",
    "tests/mcp/test_seeded.py",
    "example/tests",  # 데모 시나리오는 통째로
    "tests/shared",
)


@pytest.mark.parametrize(
    "path",
    [
        f"{EXAMPLE}/booking/models.py",  # example 앱 코드
        f"{EXAMPLE}/booking/management/commands/demo_seed.py",
        f"{EXAMPLE}/public/reset.py",
        f"{EXAMPLE}/policies.py",
        f"{EXAMPLE}/config/settings.py",  # 설정
        f"{EXAMPLE}/config/urls.py",
        f"{SCENARIOS}/test_direct.py",  # 시험 파일 자체
    ],
)
def test_example_app_change_runs_the_whole_example_and_the_kit_tests_that_import_it(
    demo: Path, path: str
) -> None:
    assert _tests(demo, path) == EXAMPLE_ONLY


def test_kit_tests_that_do_not_import_the_example_app_are_not_picked(demo: Path) -> None:
    picked = _tests(demo, f"{EXAMPLE}/booking/models.py")

    assert "tests/documents/test_plain.py" not in picked  # 권한 이름 문자열은 import 가 아니다
    assert not any(a.startswith("tests/core") or a == "tests/documents" for a in picked)


def test_example_change_with_a_module_change_runs_both(demo: Path) -> None:
    assert _tests(demo, f"{SRC}/sheets/a.py", f"{EXAMPLE}/booking/models.py") == (
        "tests/sheets",
        "tests/documents/test_app.py",
        "tests/mcp/test_seeded.py",
        "example/tests",
        "tests/shared",
    )


def test_kit_test_importing_the_example_app_runs_when_a_module_it_reaches_through_it_changes(
    demo: Path,
) -> None:
    # test_app.py 는 booking 을 거쳐 payments 에 닿는다 — documents 는 payments 를 안 쓴다
    picked = _tests(demo, f"{SRC}/payments/service.py")

    assert "tests/documents/test_app.py" in picked
    assert "tests/documents/test_plain.py" not in picked
    assert "tests/mcp/test_seeded.py" not in picked  # 시드는 storage 에 닿는다


def test_kit_test_file_is_not_repeated_when_its_folder_runs(demo: Path) -> None:
    picked = _tests(demo, f"{SRC}/notify/send.py")  # documents 가 notify 를 쓴다

    assert "tests/documents" in picked
    assert not any(a.startswith("tests/documents/") for a in picked)


def test_scenarios_come_between_module_folders_and_shared(demo: Path) -> None:
    assert _tests(demo, f"{SRC}/sheets/a.py") == (
        "tests/sheets",
        "example/tests/test_direct.py",
        "tests/shared",
    )


def test_relative_imports_inside_example_code_are_followed(tmp_path: Path) -> None:
    root = _kit(
        tmp_path,
        core="",
        a="from sandcorp_kit.core import x\n",
        b="from sandcorp_kit.core import y\n",
    )
    _example(
        root,
        {
            "example/tests/test_x.py": "from booking import services\n",
            "example/booking/__init__.py": "",
            "example/booking/services.py": "from .sub import deep\n",
            "example/booking/sub/__init__.py": "",
            "example/booking/sub/deep.py": "from sandcorp_kit.b import z\n",
        },
    )

    assert _scenarios(root, f"{SRC}/b/x.py") == ["example/tests/test_x.py"]
    assert _scenarios(root, f"{SRC}/a/x.py") == []


# 실제 저장소 — 예: 커머스만·결제만 바뀔 때


def test_real_repo_every_scenario_file_is_read() -> None:
    graph = ci_gate.example_graph(ROOT)
    files = sorted(p.name for p in (ROOT / "django" / "example" / "tests").glob("test_*.py"))

    assert sorted(Path(f).name for f in graph) == files
    assert graph["example/tests/test_commerce_scenario.py"] >= {"commerce"}
    assert graph["example/tests/test_booking_payment.py"] >= {"payments"}  # booking 을 거쳐서
    assert "core" not in {m for uses in graph.values() for m in uses}


def test_real_repo_commerce_only_picks_the_scenarios_that_reach_commerce() -> None:
    picked = _scenarios(ROOT, f"{SRC}/commerce/service.py")
    graph = ci_gate.example_graph(ROOT)

    assert picked == [f for f, uses in graph.items() if "commerce" in uses]
    assert "example/tests/test_commerce_scenario.py" in picked
    assert "example/tests/test_healthz.py" not in picked
    assert 0 < len(picked) < len(graph)


def test_real_repo_payments_only_picks_payments_and_its_users() -> None:
    picked = set(_scenarios(ROOT, f"{SRC}/payments/service.py"))
    graph = ci_gate.example_graph(ROOT)

    assert picked == {f for f, uses in graph.items() if uses & {"payments", "commerce"}}
    assert picked >= set(_scenarios(ROOT, f"{SRC}/commerce/service.py"))


def test_real_repo_kit_tests_reaching_the_example_app_are_read() -> None:
    graph = ci_gate.tests_graph(ROOT)

    assert graph["tests/audit/test_audit_track.py"] >= {"audit"}
    assert all(re.fullmatch(r"tests/[a-z0-9_]+/test_[a-z0-9_]+\.py", f) for f in graph)
    assert not any(f.startswith("tests/shared/") for f in graph)  # 늘 도는 폴더
    # 앱을 import 하지 않는 시험은 싣지 않는다
    assert "tests/commerce/test_commerce_cart.py" not in graph
    assert "tests/audit/test_audit_ip.py" not in graph


def test_real_repo_example_only_change_picks_the_example_and_the_files_importing_it() -> None:
    picked = _tests(ROOT, "django/example/booking/models.py")
    graph = ci_gate.tests_graph(ROOT)

    assert picked == (*graph, "example/tests", "tests/shared")
    assert 0 < len(graph) < len(list((ROOT / "django/tests").glob("*/test_*.py")))
