"""`spec/vectors/perm/scopes.json` — 스코프 문법·보유·위임 상한·교집합."""

import pytest

from sandcorp_kit.core.scopes import covers_all, has_scope, intersect, is_pattern, is_scope
from tests.vectors import Case, cases, load

VECTOR = load("perm/scopes.json")


@pytest.mark.parametrize(
    "case", cases(VECTOR, {"op", "value", "held", "scope", "wanted", "a", "b"})
)
def test_vector(case: Case) -> None:
    expect = case["expect"]
    got: dict[str, object]
    match case["op"]:
        case "grammar":
            got = {"pattern": is_pattern(case["value"]), "scope": is_scope(case["value"])}
        case "has":
            got = {"allowed": has_scope(case["held"], case["scope"])}
        case "covers":
            got = {"covered": covers_all(case["held"], case["wanted"])}
        case "intersect":
            got = {"scopes": sorted(intersect(case["a"], case["b"]))}
        case op:
            pytest.fail(f"모르는 op {op!r}")
    assert got == expect


def test_required_scope_must_be_concrete() -> None:
    with pytest.raises(ValueError):
        has_scope(["*"], "booking.*")
