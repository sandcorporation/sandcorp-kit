"""`tools/pytest_probe.py` — 질의·fixture 계측 플러그인(로컬 전용, #192)."""

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

ROOT = Path(__file__).resolve().parents[3]


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "pytest_probe", ROOT / "tools" / "pytest_probe.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclass 가 모듈을 찾는다
    spec.loader.exec_module(module)
    return module


probe = _load()


def test_shape_erases_values_and_kind_names_the_statement() -> None:
    a = "SELECT x FROM t WHERE id = 17 AND name = 'a''b'"
    b = "SELECT   x FROM t\nWHERE id = 9001 AND name = 'zz'"

    assert probe.shape(a) == probe.shape(b) == "SELECT x FROM t WHERE id = N AND name = 'S'"
    assert [
        probe.kind_of(q) for q in ("select 1", "  SAVEPOINT s1", "RELEASE SAVEPOINT s1", "")
    ] == [
        "SELECT",
        "SAVEPOINT",
        "RELEASE",
        "?",
    ]


def test_wrapper_counts_queries_by_kind_phase_and_open_fixture() -> None:
    state = probe.STATE
    saved = (state.phase, state.nodeid, list(state.stack))
    try:
        state.by_kind.clear()
        state.by_phase.clear()
        state.by_shape.clear()
        state.by_test.clear()
        state.stack.clear()
        state.phase, state.nodeid = "setup", "tests/test_x.py::test_y"
        probe._enter("world", "setup")
        out = probe._wrapper(lambda sql, params, many, ctx: "ok", "SELECT 1", None, False, {})
        queries = state.stack[-1].queries
        probe._leave("function", True)

        assert out == "ok"
        assert queries == 1
        assert state.by_kind["SELECT"].n == 1
        assert state.by_phase["setup"].n == 1
        assert state.by_test["tests/test_x.py::test_y"].n == 1
        assert state.fixtures["world"].autouse and state.fixtures["world"].setup_queries == 1
    finally:
        state.phase, state.nodeid = saved[0], saved[1]
        state.stack[:] = saved[2]
        state.fixtures.pop("world", None)
        state.by_kind.clear()
        state.by_phase.clear()
        state.by_shape.clear()
        state.by_test.clear()
        state.modules.clear()


def test_fixed_cost_counts_only_function_scope_autouse() -> None:
    state = probe.STATE
    state.fixtures["_a"] = probe.FixtureStat(
        scope="Scope.FUNCTION", autouse=True, calls=10, setup_s=0.01
    )
    state.fixtures["_b"] = probe.FixtureStat(
        scope="Scope.SESSION", autouse=True, calls=1, setup_s=5.0
    )
    state.fixtures["_c"] = probe.FixtureStat(
        scope="Scope.FUNCTION", autouse=False, calls=10, setup_s=9.0
    )
    try:
        fixed = probe._fixed_cost()
        assert [
            row["fixture"] for row in fixed["fixtures"] if row["fixture"] in {"_a", "_b", "_c"}
        ] == ["_a"]
        row = next(r for r in fixed["fixtures"] if r["fixture"] == "_a")
        assert row["ms_per_test"] == 1.0
    finally:
        for name in ("_a", "_b", "_c"):
            state.fixtures.pop(name, None)
