"""`spec/vectors/privacy/masking.json` 실행기 — 종류별 마스킹·글 속 번호 걸러내기·되올림 판별."""

from __future__ import annotations

import pytest

from sandcorp_kit.privacy import masking
from tests.vectors import Case, cases, load

VECTOR = load("privacy/masking.json")


@pytest.mark.parametrize("case", cases({"cases": VECTOR["mask"]}, {"kind", "input"}))
def test_mask(case: Case) -> None:
    assert masking.mask(case["kind"], case["input"]) == case["expect"]


@pytest.mark.parametrize("case", cases({"cases": VECTOR["scrub_text"]}, {"input"}))
def test_scrub_text(case: Case) -> None:
    assert masking.scrub_text(case["input"]) == case["expect"]


@pytest.mark.parametrize("case", cases({"cases": VECTOR["looks_masked"]}, {"input"}))
def test_looks_masked(case: Case) -> None:
    assert masking.looks_masked(case["input"]) is case["expect"]


def test_every_pii_kind_has_a_rule_and_none_value_stays() -> None:
    assert masking.mask("name", None) is None
    assert set(masking.RULES) == {c["kind"] for c in VECTOR["mask"]}


def test_unknown_kind_is_rejected() -> None:
    with pytest.raises(ValueError, match="모르는"):
        masking.set_rule("nickname", str)
