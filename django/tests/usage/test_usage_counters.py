"""카운터 — 조건부 UPDATE 로 넘침 없음, 여러 규칙 묶음 롤백, 창 넘어감, 테넌트 격리."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from django.db import connection

from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import NoTenantContext
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.usage import counters, service
from sandcorp_kit.usage.errors import UsageLimitExceeded
from sandcorp_kit.usage.models import UsageBucket, UsageCounter
from sandcorp_kit.usage.rules import ENTRY_HTTP, Rule
from tests.usage_helpers import NOON, principal, usage_rules

pytestmark = pytest.mark.django_db

A = Rule("a.tenant.day", limit=3, entry="http", call_types=("chat",))
B = Rule("b.tenant.day", limit=1, entry="http", call_types=("chat",))


@pytest.fixture
def hanbit() -> Tenant:
    return Tenant.objects.create(slug="hanbit", name="한빛")


def _used(tenant: Tenant) -> dict[str, int]:
    with with_tenant(tenant):
        return {c.rule_key: c.used for c in UsageCounter.objects.all()}


def test_exactly_the_limit_passes_and_the_next_is_rejected(hanbit: Tenant) -> None:
    with usage_rules(A), with_tenant(hanbit), use_clock(FixedClock(NOON)):
        for _ in range(3):
            counters.consume(ENTRY_HTTP, "chat")
        with pytest.raises(UsageLimitExceeded):
            counters.consume(ENTRY_HTTP, "chat")
        assert UsageCounter.objects.get().used == 3


def test_other_tenant_is_not_affected(hanbit: Tenant) -> None:
    other = Tenant.objects.create(slug="other", name="다른")
    with usage_rules(B), use_clock(FixedClock(NOON)):
        with with_tenant(hanbit):
            counters.consume(ENTRY_HTTP, "chat")
            with pytest.raises(UsageLimitExceeded):
                counters.consume(ENTRY_HTTP, "chat")
        with with_tenant(other):
            counters.consume(ENTRY_HTTP, "chat")  # 다른 테넌트는 자기 카운터
    assert _used(hanbit) == {"b.tenant.day": 1}
    assert _used(other) == {"b.tenant.day": 1}


def test_tenants_see_only_their_own_rows(hanbit: Tenant) -> None:
    other = Tenant.objects.create(slug="other", name="다른")
    with usage_rules(A), use_clock(FixedClock(NOON)):
        for tenant in (hanbit, other):
            with with_tenant(tenant):
                counters.consume(ENTRY_HTTP, "chat")
                service.record(principal(tenant), call_type="chat", model="m")
    for tenant in (hanbit, other):
        with with_tenant(tenant):
            assert UsageBucket.objects.count() == 1
            assert UsageCounter.objects.get().tenant_id == tenant.pk
            assert UsageBucket.objects.get().tenant_id == tenant.pk


def test_no_tenant_context_refuses_to_write() -> None:
    with usage_rules(A), pytest.raises(NoTenantContext):
        counters.consume(ENTRY_HTTP, "chat")


def test_next_day_starts_a_new_window_and_passes(hanbit: Tenant) -> None:
    with usage_rules(B), with_tenant(hanbit):
        with use_clock(FixedClock(NOON)):
            counters.consume(ENTRY_HTTP, "chat")
            with pytest.raises(UsageLimitExceeded):
                counters.consume(ENTRY_HTTP, "chat")
        with use_clock(FixedClock(NOON + timedelta(days=1))):
            counters.consume(ENTRY_HTTP, "chat")
        keys = sorted(UsageCounter.objects.values_list("window_key", flat=True))
    assert keys == ["2026-03-10", "2026-03-11"]


def test_window_end_is_next_kst_midnight(hanbit: Tenant) -> None:
    with usage_rules(A), with_tenant(hanbit), use_clock(FixedClock(NOON)):
        counters.consume(ENTRY_HTTP, "chat")
        assert UsageCounter.objects.get().window_end == datetime(2026, 3, 10, 15, 0, tzinfo=UTC)


def test_rejection_rolls_back_every_counter_of_the_call(hanbit: Tenant) -> None:
    """한 호출이 여러 카운터를 올리다 하나가 막히면 앞서 올린 것도 되돌린다."""
    with usage_rules(A, B), with_tenant(hanbit), use_clock(FixedClock(NOON)):
        counters.consume(ENTRY_HTTP, "chat")  # a=1, b=1
        with pytest.raises(UsageLimitExceeded) as raised:
            counters.consume(ENTRY_HTTP, "chat")  # a 는 되지만 b 가 막는다
        assert raised.value.extra["rule"] == "b.tenant.day"
        assert {c.rule_key: c.used for c in UsageCounter.objects.all()} == {
            "a.tenant.day": 1,
            "b.tenant.day": 1,
        }


def test_rules_are_consumed_in_key_order(hanbit: Tenant) -> None:
    both_full = (
        Rule("a.tenant.day", limit=0, entry="http"),
        Rule("b.tenant.day", limit=0, entry="http"),
    )
    with (
        usage_rules(*reversed(both_full)),
        with_tenant(hanbit),
        use_clock(FixedClock(NOON)),
        pytest.raises(UsageLimitExceeded) as raised,
    ):
        counters.consume(ENTRY_HTTP, "chat")
    assert raised.value.extra["rule"] == "a.tenant.day"


def test_zero_limit_blocks_everything_and_leaves_no_row(hanbit: Tenant) -> None:
    with usage_rules(Rule("a.tenant.day", limit=0, entry="http")), with_tenant(hanbit):
        with use_clock(FixedClock(NOON)), pytest.raises(UsageLimitExceeded):
            counters.consume(ENTRY_HTTP, "chat")
        assert UsageCounter.objects.count() == 0  # 거절된 시도는 행도 남기지 않는다


def test_no_rule_means_no_rows_and_no_error(hanbit: Tenant) -> None:
    with usage_rules(), with_tenant(hanbit), use_clock(FixedClock(NOON)):
        counters.consume(ENTRY_HTTP, "chat")
        service.check(principal(hanbit), call_type="chat")
        assert UsageCounter.objects.count() == 0


def test_limit_comes_from_settings_override_at_call_time(hanbit: Tenant) -> None:
    config = {"RULES": [{"key": "a.tenant.day", "limit": 1}]}
    with usage_rules(A, config=config), with_tenant(hanbit), use_clock(FixedClock(NOON)):
        counters.consume(ENTRY_HTTP, "chat")
        with pytest.raises(UsageLimitExceeded):
            counters.consume(ENTRY_HTTP, "chat")


def test_unique_key_is_enforced_by_the_database(hanbit: Tenant) -> None:
    from django.db import IntegrityError, transaction

    with with_tenant(hanbit):
        UsageCounter.objects.create(rule_key="a.b", scope_key="-", window_key="2026-03-10")
        with pytest.raises(IntegrityError), transaction.atomic():
            UsageCounter.objects.create(rule_key="a.b", scope_key="-", window_key="2026-03-10")
    assert connection.vendor  # 어느 DB 에서든 같다
