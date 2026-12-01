"""벡터 `ai/cost.json` — 원화 비용·예약액·예산 달."""

from datetime import datetime
from decimal import Decimal

import pytest

from sandcorp_kit.ai import budget
from sandcorp_kit.ai.providers import LlmRequest, Message, Usage
from tests.vectors import Case, cases, load

VECTOR = load("ai/cost.json")
PRICE = budget.Price(
    *(Decimal(VECTOR["fixtures"]["price"][k]) for k in ("input", "output", "cached"))
)
FX = Decimal(VECTOR["fixtures"]["krw_per_usd"])


@pytest.mark.parametrize("case", cases(VECTOR, {"usage", "reserve", "at"}))
def test_cost(case: Case) -> None:
    got: dict[str, object]
    if "usage" in case:
        u = case["usage"]
        got = {"cost_krw": str(budget.cost(PRICE, Usage(u["in"], u["out"], u["cached"]), FX))}
    elif "reserve" in case:
        r = case["reserve"]
        request = LlmRequest("m", r["system"], [Message("user", r["message"])], r["max_tokens"])
        got = {
            "input_tokens": budget.estimate_input_tokens(request),
            "cost_krw": str(budget.max_cost(PRICE, request, FX)),
        }
    else:
        got = {"month": budget.month_of(datetime.fromisoformat(case["at"]))}
    assert got == case["expect"]
