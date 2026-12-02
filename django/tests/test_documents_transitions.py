"""문서 전이표 — 표 모양은 벡터(`spec/vectors/documents/transitions.json`)와 같고, 표 밖의 이동은
거부한다(규약: spec/modules/documents.md 「전이표」)."""

from __future__ import annotations

import pytest

from sandcorp_kit.core.transitions import IllegalTransition
from sandcorp_kit.documents.service import DOCUMENTS
from tests.vectors import load


def test_table_matches_vector() -> None:
    assert DOCUMENTS.as_table() == load("documents/transitions.json")


@pytest.mark.parametrize(
    ("source", "edge"),
    [
        ("issued", "issue"),  # 발행한 문서를 다시 발행하지 않는다
        ("void", "issue"),  # 무효는 되살리지 않는다
        ("void", "void"),
    ],
)
def test_rejects_moves_outside_the_table(source: str, edge: str) -> None:
    with pytest.raises(IllegalTransition):
        DOCUMENTS.check(source, edge)


@pytest.mark.parametrize(
    ("source", "edge"), [("draft", "issue"), ("draft", "void"), ("issued", "void")]
)
def test_allows_the_table_moves(source: str, edge: str) -> None:
    DOCUMENTS.check(source, edge)
