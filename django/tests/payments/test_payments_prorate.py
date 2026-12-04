"""`prorate` — 언어 중립 벡터(`spec/vectors/payments/prorate.json`) 재생과 불변식."""

from __future__ import annotations

import json
from datetime import date, datetime
from typing import Any

import pytest

from sandcorp_kit.payments.prorate import Rounding, prorate
from tests.vectors import VECTORS

DOC = json.loads((VECTORS / "payments" / "prorate.json").read_text())


def call(raw: dict[str, Any]) -> dict[str, int]:
    """벡터 입력(JSON) → `prorate` 호출. 날짜는 ISO 문자열이다."""
    fields: dict[str, Any] = {
        "basis": raw["basis"],
        "used": raw.get("used"),
        "total": raw.get("total"),
    }
    if "rounding" in raw:
        fields["rounding"] = Rounding(**raw["rounding"])
    day = date.fromisoformat
    start = day(raw["period_start"]) if "period_start" in raw else date(2026, 1, 1)
    end = day(raw["period_end"]) if "period_end" in raw else date(2026, 1, 1)
    at = day(raw["effective_at"]) if "effective_at" in raw else date(2026, 1, 1)
    return prorate(raw["amount"], start, end, at, **fields).as_dict()


@pytest.mark.parametrize("case", DOC["cases"], ids=lambda c: c["name"])
def test_vectors(case: dict[str, Any]) -> None:
    assert call(case["input"]) == case["expect"]


@pytest.mark.parametrize("case", DOC["errors"], ids=lambda c: c["name"])
def test_invalid_inputs_are_refused(case: dict[str, Any]) -> None:
    with pytest.raises((ValueError, TypeError)):
        call(case["input"])


def test_rounding_has_no_default() -> None:
    with pytest.raises(TypeError):
        prorate(1000, date(2026, 4, 1), date(2026, 4, 30), date(2026, 4, 10))  # type: ignore[call-arg]


def test_a_datetime_is_refused_dates_only() -> None:
    with pytest.raises(TypeError):
        prorate(
            1000,
            date(2026, 4, 1),
            date(2026, 4, 30),
            datetime(2026, 4, 10, 9, 0),
            rounding=Rounding(1, "floor"),
        )


@pytest.mark.parametrize("mode", ["floor", "ceil", "half_up"])
@pytest.mark.parametrize("unit", [1, 10, 100])
def test_invariants_over_every_effective_date(unit: int, mode: str) -> None:
    """어느 날 해지하든 쓴 금액 + 돌려줄 금액 = 금액이고, 늦게 해지할수록 쓴 금액은 줄지 않는다."""
    start, end = date(2026, 2, 1), date(2026, 3, 31)
    rounding = Rounding(unit, mode)  # type: ignore[arg-type]
    previous = -1
    for offset in range(-3, 65):
        at = date.fromordinal(start.toordinal() + offset)
        got = prorate(99991, start, end, at, rounding=rounding)
        assert got.used + got.refundable == 99991
        assert 0 <= got.used <= 99991
        assert got.used >= previous
        previous = got.used
    assert prorate(99991, start, end, start, rounding=rounding).used == 0
    assert prorate(99991, start, end, date(2026, 4, 1), rounding=rounding).used == min(
        rounding.apply(99991, 1), 99991
    )
