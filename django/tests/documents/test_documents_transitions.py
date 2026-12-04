"""문서 전이표 — 표 모양은 벡터(`spec/vectors/documents/transitions.json`)와 같고, 표 밖의 이동은
거부한다(규약: spec/modules/documents.md 「전이표」)."""

from __future__ import annotations

import pytest

from sandcorp_kit.core.transitions import IllegalTransition
from sandcorp_kit.documents.service import DOCUMENTS
from sandcorp_kit.documents.signing import SIGN_REQUESTS
from tests.vectors import load


def test_table_matches_vector() -> None:
    assert DOCUMENTS.as_table() == load("documents/transitions.json")


def test_sign_table_matches_vector() -> None:
    assert SIGN_REQUESTS.as_table() == load("documents/sign_transitions.json")


@pytest.mark.parametrize(
    ("source", "edge"),
    [
        ("issued", "issue"),  # 발행한 문서를 다시 발행하지 않는다
        ("void", "issue"),  # 무효는 되살리지 않는다
        ("void", "void"),
        ("void", "reissue"),
        ("draft", "reissue"),  # 발행 전에는 다시 발행할 것이 없다
        ("signed", "void"),  # 서명한 문서는 무효로 못 돌린다
        ("signed", "sign"),
        ("draft", "sign"),
    ],
)
def test_rejects_moves_outside_the_table(source: str, edge: str) -> None:
    with pytest.raises(IllegalTransition):
        DOCUMENTS.check(source, edge)


@pytest.mark.parametrize(
    ("source", "edge"),
    [
        ("draft", "issue"),
        ("draft", "void"),
        ("issued", "void"),
        ("issued", "reissue"),
        ("issued", "sign"),
    ],
)
def test_allows_the_table_moves(source: str, edge: str) -> None:
    DOCUMENTS.check(source, edge)


@pytest.mark.parametrize(
    ("source", "edge"),
    [
        ("signed", "sign"),  # 서명은 한 번
        ("sent", "sign"),  # 서명 화면을 열기 전에는 서명 없다
        ("declined", "view"),
        ("locked", "view"),
        ("expired", "sign"),
        ("signed", "expire"),
        ("locked", "lock"),
    ],
)
def test_sign_requests_reject_moves_outside_the_table(source: str, edge: str) -> None:
    with pytest.raises(IllegalTransition):
        SIGN_REQUESTS.check(source, edge)


@pytest.mark.parametrize(
    ("source", "edge"),
    [
        ("sent", "view"),
        ("sent", "decline"),
        ("viewed", "sign"),
        ("viewed", "lock"),
        ("sent", "expire"),
    ],
)
def test_sign_requests_allow_the_table_moves(source: str, edge: str) -> None:
    SIGN_REQUESTS.check(source, edge)
