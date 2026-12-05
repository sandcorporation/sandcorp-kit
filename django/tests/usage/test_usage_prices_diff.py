"""`kit_usage prices-diff` — 원천(Slot `usage.price_source`)과 단가표 대조. 표는 고치지 않는다."""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from io import StringIO

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.outbound.testing import FakeNetwork
from sandcorp_kit.usage import service
from sandcorp_kit.usage.fakes import FakePriceSource
from sandcorp_kit.usage.litellm import LitellmPriceSource, parse_list
from sandcorp_kit.usage.prices_diff import parse_tolerance
from sandcorp_kit.usage.pricing import Price
from sandcorp_kit.usage.slots import price_source
from sandcorp_kit.usage.values import Usage
from tests.usage_helpers import NOON, principal, usage_rules

pytestmark = pytest.mark.django_db

OURS = {
    "fake:demo-small": {"input": "3", "output": "15", "cached": "0.3"},
    "fake:only-ours": {"input": "1", "output": "2"},
    "fake:close": {"input": "10", "output": "20"},
}


def _price(given: str, out: str, cached: str | None = None) -> Price:
    return Price(Decimal(given), Decimal(out), Decimal(cached or given))


@pytest.fixture
def hanbit() -> Tenant:
    return Tenant.objects.create(slug="hanbit", name="한빛")


def _used(tenant: Tenant, *models: str) -> None:
    with use_clock(FixedClock(NOON)), with_tenant(tenant):
        for model in models:
            service.record(
                principal(tenant), call_type="chat", model=model, usage=Usage(input=1, output=1)
            )


def _run(remote: dict[str, Price], *args: str, at: datetime = NOON) -> str:
    out = StringIO()
    with (
        use_clock(FixedClock(at)),
        price_source.override({"litellm": FakePriceSource(prices=remote)}),
    ):
        call_command("kit_usage", "prices-diff", *args, stdout=out)
    return out.getvalue()


def test_reports_missing_different_and_ours_only_without_touching_the_table(
    hanbit: Tenant,
) -> None:
    remote = {
        "fake:demo-small": _price("3", "18", "0.3"),  # 출력 단가가 20% 다르다
        "fake:close": _price("10.05", "20"),  # 0.5% — 허용 안
        "fake:brand-new": _price("5", "9"),  # 우리 표에 없는데 쓰고 있다
    }
    with usage_rules(prices=OURS):
        _used(hanbit, "fake:brand-new", "fake:unknown-to-all", "fake:close")
        text = _run(remote)
        from sandcorp_kit.usage.conf import usage_settings

        assert dict(usage_settings()["PRICES"]) == OURS  # type: ignore[call-overload]
    lines = text.splitlines()
    assert "missing fake:brand-new remote=5/9/5" in lines
    assert "missing fake:unknown-to-all remote=unknown" in lines
    assert "different fake:demo-small ours=3/15/0.3 remote=3/18/0.3" in lines
    assert "ours_only fake:only-ours" in lines
    assert not any("fake:close" in line and "different" in line for line in lines)
    assert lines[-1] == "missing=2 different=1 ours_only=1"


def test_check_exits_1_only_when_there_is_a_difference(hanbit: Tenant) -> None:
    same = {
        "fake:demo-small": _price("3", "15", "0.3"),
        "fake:only-ours": _price("1", "2"),
        "fake:close": _price("10", "20"),
    }
    with usage_rules(prices=OURS):
        assert _run(same, "--check").splitlines()[-1] == "missing=0 different=0 ours_only=0"
        with pytest.raises(CommandError) as raised:
            _run({}, "--check")
    assert raised.value.returncode == 1


def test_models_outside_the_last_30_days_are_not_reported_missing(hanbit: Tenant) -> None:
    with usage_rules(prices=OURS), use_clock(FixedClock(NOON)):
        _used(hanbit, "fake:old")
    with usage_rules(prices=OURS):
        assert "missing fake:old" in _run({}, at=NOON + timedelta(days=29))
        assert "missing fake:old" not in _run({}, at=NOON + timedelta(days=31))


def test_tolerance_is_parsed_and_bounded() -> None:
    assert parse_tolerance("1%") == Decimal("0.01")
    assert parse_tolerance("0.5") == Decimal("0.5")
    for bad in ("-1%", "200%", "abc"):
        with pytest.raises(Exception, match="허용 오차"):
            parse_tolerance(bad)


def test_litellm_list_becomes_per_million_prices() -> None:
    table = parse_list(
        {
            "sample_spec": {"note": "doc"},
            "gpt-x": {
                "input_cost_per_token": 0.000003,
                "output_cost_per_token": 0.000015,
                "cache_read_input_token_cost": 3e-7,
                "litellm_provider": "openai",
            },
            "anthropic/claude-y": {"input_cost_per_token": 1e-6, "output_cost_per_token": 5e-6},
            "image-only": {"output_cost_per_image": 0.04},
        }
    )
    assert table["gpt-x"] == _price("3", "15", "0.3")
    assert table["openai:gpt-x"] == table["gpt-x"]
    assert table["anthropic:claude-y"] == _price("1", "5")  # 캐시 단가가 없으면 입력과 같다
    assert "image-only" not in table and "sample_spec" not in table


def test_litellm_adapter_fetches_through_the_configured_transmitter() -> None:
    url = "https://prices.example/list.json"
    net = FakeNetwork({"prices.example": ["93.184.215.14"]})
    net.reply(url, json={"gpt-x": {"input_cost_per_token": 2e-6, "output_cost_per_token": 4e-6}})
    options = {"URL": url}
    from sandcorp_kit.core.ext import AccountRef

    source = LitellmPriceSource(
        options,
        account=AccountRef("usage.price_source", "litellm", "default", "default"),
        transport=LitellmPriceSource.transmitter(options, network=net.network),
    )
    assert source.fetch() == {"gpt-x": _price("2", "4")}
    assert [call.target for call in net.calls] == ["/list.json"]
