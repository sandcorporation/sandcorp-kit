"""벡터 `usage/cost.json`·`usage/window.json` — 비용·단가 조회·창(분·일·월·누적)."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

import pytest
from django.conf import settings
from django.test import override_settings

from sandcorp_kit.usage import pricing, windows
from sandcorp_kit.usage.values import Usage
from tests.vectors import Case, cases, load

COST = load("usage/cost.json")
WINDOW = load("usage/window.json")


def _kit(vector: dict[str, object]) -> dict[str, object]:
    fixtures = vector["fixtures"]
    assert isinstance(fixtures, dict)
    usage = {"TZ": fixtures.get("tz", "Asia/Seoul"), "PRICES": fixtures.get("prices", {})}
    return {**settings.SANDCORP_KIT, "USAGE": usage}


def _shown(value: Decimal) -> str:
    return f"{value:f}"


@pytest.mark.parametrize("case", cases(COST, {"model", "provider", "usage"}))
def test_cost_vector(case: Case) -> None:
    with override_settings(SANDCORP_KIT=_kit(COST)):
        unit = pricing.price(case["model"], case.get("provider"))
        got: dict[str, object]
        if "usage" in case:
            assert unit is not None
            u = case["usage"]
            got = {"cost_usd": _shown(pricing.cost(unit, Usage(u["in"], u["out"], u["cached"])))}
        elif unit is None:
            got = {"price": None}
        else:
            got = {
                "price": {
                    "input": _shown(unit.input),
                    "output": _shown(unit.output),
                    "cached": _shown(unit.cached),
                }
            }
    assert got == case["expect"]


@pytest.mark.parametrize("case", cases(WINDOW, {"at", "window"}))
def test_window_vector(case: Case) -> None:
    at = datetime.fromisoformat(case["at"])
    with override_settings(SANDCORP_KIT=_kit(WINDOW)):
        window = windows.window_of(case.get("window", "day"), at)
        got = {
            "key": window.key,
            "end": None if window.end is None else window.end.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "retry_after": windows.retry_after(window, at),
        }
    assert got == case["expect"]
