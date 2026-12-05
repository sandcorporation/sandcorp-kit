"""문의 전이표 — 표 모양은 벡터(`spec/vectors/inquiry/transitions.json`)와 같고, 표 밖의 이동은
거부한다(규약: spec/modules/inquiry.md 「상태」)."""

from __future__ import annotations

import pytest

from sandcorp_kit.core.transitions import IllegalTransition
from sandcorp_kit.inquiry.models import Inquiry
from sandcorp_kit.inquiry.states import INQUIRIES, can
from tests.vectors import load

STATES = ("open", "answered", "closed")
EDGES = ("answer", "close")
ALLOWED = {("open", "answer"), ("open", "close"), ("answered", "close")}


def test_table_matches_vector() -> None:
    assert INQUIRIES.as_table() == load("inquiry/transitions.json")


def test_every_state_has_a_kind_and_the_table_has_no_problems() -> None:
    assert set(INQUIRIES.kinds) == {s.value for s in Inquiry.Status} == set(STATES)
    assert INQUIRIES.problems() == []


def test_closed_has_no_outgoing_edge() -> None:
    assert not [edge for edge in EDGES if can("closed", edge)]


@pytest.mark.parametrize(("source", "edge"), sorted(ALLOWED))
def test_allows_the_table_moves(source: str, edge: str) -> None:
    assert can(source, edge)
    INQUIRIES.check(source, edge)


@pytest.mark.parametrize(
    ("source", "edge"), [(s, e) for s in STATES for e in EDGES if (s, e) not in ALLOWED]
)
def test_rejects_moves_outside_the_table(source: str, edge: str) -> None:
    assert not can(source, edge)
    with pytest.raises(IllegalTransition):
        INQUIRIES.check(source, edge)


def test_a_new_inquiry_starts_only_in_open() -> None:
    INQUIRIES.check_initial("open")
    for state in ("answered", "closed"):
        with pytest.raises(IllegalTransition):
            INQUIRIES.check_initial(state)
