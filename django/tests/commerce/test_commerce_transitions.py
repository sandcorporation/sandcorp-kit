"""주문 전이표 — 표 모양은 벡터(`spec/vectors/commerce/transitions.json`)와 같고, 표 밖의 이동은
거부한다(규약: spec/modules/commerce.md 「전이표」)."""

from __future__ import annotations

import pytest

from sandcorp_kit.commerce.models import Order
from sandcorp_kit.commerce.service import COMMERCE
from sandcorp_kit.core.transitions import IllegalTransition
from tests.vectors import load

EDGES = {
    "pay": (["pending_payment"], "paid"),
    "oversold": (["pending_payment"], "refund_required"),
    "late_pay": (["cancelled"], "refund_required"),
    "cancel": (["pending_payment"], "cancelled"),
    "fulfill": (["paid"], "fulfilled"),
    "refund": (["paid", "refund_required"], "refunded"),
}
STATES = [value for value, _ in Order.Status.choices]
DONE = ["fulfilled", "refunded"]


def test_table_matches_vector() -> None:
    assert COMMERCE.as_table() == load("commerce/transitions.json")


def test_kinds_cover_every_status() -> None:
    table = COMMERCE.as_table()
    kinds = table["kinds"]
    assert isinstance(kinds, dict)
    assert sorted(kinds) == sorted(STATES)
    assert sorted(state for state, kind in kinds.items() if kind == "done") == sorted(DONE)


def test_edges_are_the_designed_six() -> None:
    table = COMMERCE.as_table()
    edges = table["edges"]
    assert isinstance(edges, dict)
    assert sorted(edges) == sorted(EDGES)
    for name, (sources, target) in EDGES.items():
        assert sorted(edges[name]["from"]) == sorted(sources)
        assert edges[name]["to"] == target


@pytest.mark.parametrize(
    ("source", "edge"),
    [(source, edge) for edge, (sources, _) in EDGES.items() for source in sources],
)
def test_allows_the_table_moves(source: str, edge: str) -> None:
    COMMERCE.check(source, edge)
    assert COMMERCE.can(source, edge)


@pytest.mark.parametrize(
    ("source", "edge"),
    [
        (source, edge)
        for edge, (sources, _) in EDGES.items()
        for source in STATES
        if source not in sources
    ],
)
def test_rejects_moves_outside_the_table(source: str, edge: str) -> None:
    with pytest.raises(IllegalTransition):
        COMMERCE.check(source, edge)
    assert not COMMERCE.can(source, edge)


@pytest.mark.parametrize("source", DONE)
def test_no_edge_leaves_a_done_state(source: str) -> None:
    assert not [edge for edge in EDGES if COMMERCE.can(source, edge)]


def test_only_pending_payment_is_initial() -> None:
    COMMERCE.check_initial("pending_payment")
    for state in STATES:
        if state != "pending_payment":
            with pytest.raises(IllegalTransition):
                COMMERCE.check_initial(state)
