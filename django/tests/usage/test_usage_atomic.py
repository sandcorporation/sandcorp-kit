"""한 호출에 카운터가 여럿 — 한 `atomic` 안에서 순서대로 올리고 하나라도 막히면 통째 롤백."""

from __future__ import annotations

import pytest

from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.usage import counters
from sandcorp_kit.usage.cachepath import Hit
from sandcorp_kit.usage.errors import UsageLimitExceeded
from sandcorp_kit.usage.models import UsageCounter
from sandcorp_kit.usage.rules import ENTRY_HTTP, Rule
from tests.usage_helpers import NOON, usage_rules

pytestmark = pytest.mark.django_db

A = Rule("a.tenant.day", limit=5, entry="http")
B = Rule("b.visitor.day", limit=1, scope="key:visitor", entry="http")
C = Rule("c.tenant.month", limit=5, window="month", entry="http")


@pytest.fixture
def hanbit() -> Tenant:
    return Tenant.objects.create(slug="hanbit", name="한빛")


def _used() -> dict[tuple[str, str], int]:
    return {(c.rule_key, c.scope_key): c.used for c in UsageCounter.objects.all()}


def test_one_call_raises_every_matching_counter(hanbit: Tenant) -> None:
    with usage_rules(A, B, C), with_tenant(hanbit), use_clock(FixedClock(NOON)):
        counters.consume(ENTRY_HTTP, "chat", keys={"visitor": "v"})
        assert _used() == {
            ("a.tenant.day", "-"): 1,
            ("b.visitor.day", "v"): 1,
            ("c.tenant.month", "-"): 1,
        }


def test_a_blocked_counter_rolls_back_the_ones_raised_before_it(hanbit: Tenant) -> None:
    with usage_rules(A, B, C), with_tenant(hanbit), use_clock(FixedClock(NOON)):
        counters.consume(ENTRY_HTTP, "chat", keys={"visitor": "v"})
        with pytest.raises(UsageLimitExceeded) as raised:
            counters.consume(ENTRY_HTTP, "chat", keys={"visitor": "v"})
        assert raised.value.extra["rule"] == "b.visitor.day"
        # A(앞) 은 올랐다가 롤백, C(뒤) 는 닿지도 않았다 — 거절된 시도는 아무 한도도 쓰지 않는다
        assert _used() == {
            ("a.tenant.day", "-"): 1,
            ("b.visitor.day", "v"): 1,
            ("c.tenant.month", "-"): 1,
        }


def test_a_new_row_created_before_the_blocked_one_is_not_left_behind(hanbit: Tenant) -> None:
    zero = Rule("z.tenant.day", limit=0, entry="http")
    with usage_rules(A, zero), with_tenant(hanbit), use_clock(FixedClock(NOON)):
        with pytest.raises(UsageLimitExceeded):
            counters.consume(ENTRY_HTTP, "chat")
        assert _used() == {}  # A 의 첫 행도 만들어지지 않았다


def test_counters_are_raised_in_rule_key_then_scope_key_order(
    hanbit: Tenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    order: list[tuple[str, str]] = []
    real = counters._consume_one

    def spy(hit: Hit) -> bool:
        order.append((hit.rule.key, hit.scope_key))
        return real(hit)

    monkeypatch.setattr(counters, "_consume_one", spy)
    with (
        usage_rules(C, B, A),
        with_tenant(hanbit),
        use_clock(FixedClock(NOON)),
    ):  # 선언 순서는 거꾸로
        counters.consume(ENTRY_HTTP, "chat", keys={"visitor": "v"})
    assert order == [("a.tenant.day", "-"), ("b.visitor.day", "v"), ("c.tenant.month", "-")]
