"""`usage.record`·`usage.check` — 일 버킷 더하기, 단가 없는 모델, 막지 않음, 입력 검사."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import InvalidArgs, NotPermitted
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.usage import service
from sandcorp_kit.usage.errors import UsageLimitExceeded
from sandcorp_kit.usage.models import UsageBucket, UsageCounter
from sandcorp_kit.usage.rules import Rule
from sandcorp_kit.usage.values import Usage
from tests.usage_helpers import NOON, principal, usage_rules

pytestmark = pytest.mark.django_db

LLM = Rule("llm.tenant.day", limit=2, call_types=("chat",))


@pytest.fixture
def hanbit() -> Tenant:
    return Tenant.objects.create(slug="hanbit", name="한빛")


def _record(who: Principal, **kwargs: object) -> service.Recorded:
    args: dict[str, object] = {"call_type": "chat", "provider": "fake", "model": "demo-small"}
    return service.record(who, **{**args, **kwargs})  # type: ignore[arg-type]


def test_record_adds_to_todays_kst_bucket(hanbit: Tenant) -> None:
    with usage_rules(), with_tenant(hanbit), use_clock(FixedClock(NOON)):
        got = _record(principal(hanbit), usage=Usage(input=1000, output=500))
        bucket = UsageBucket.objects.get()
    assert got == service.Recorded(cost_usd=Decimal("0.010500"), unpriced=False)
    assert (bucket.date, bucket.call_type, bucket.model, bucket.subject) == (
        date(2026, 3, 10),
        "chat",
        "fake:demo-small",
        "",
    )
    assert (bucket.requests, bucket.input_tokens, bucket.output_tokens, bucket.cached_tokens) == (
        1,
        1000,
        500,
        0,
    )
    assert (bucket.cost_usd, bucket.unpriced_requests) == (Decimal("0.010500"), 0)
    assert (bucket.source, bucket.complete) == ("record", True)


def test_date_is_the_kst_date_not_the_utc_date(hanbit: Tenant) -> None:
    from datetime import UTC, datetime

    late = datetime(2026, 3, 9, 16, 0, tzinfo=UTC)  # 서울 3/10 01:00
    with usage_rules(), with_tenant(hanbit):
        _record(principal(hanbit), at=late)
        assert UsageBucket.objects.get().date == date(2026, 3, 10)


def test_same_key_accumulates_and_other_key_is_a_new_row(hanbit: Tenant) -> None:
    with usage_rules(), with_tenant(hanbit), use_clock(FixedClock(NOON)):
        who = principal(hanbit)
        _record(who, usage=Usage(input=10, output=1))
        _record(who, usage=Usage(input=5, output=2, cached=100))
        _record(who, subject="user:7")
        rows = {b.subject: b for b in UsageBucket.objects.all()}
    assert set(rows) == {"", "user:7"}
    assert (rows[""].requests, rows[""].input_tokens, rows[""].output_tokens) == (2, 15, 3)
    assert rows[""].cached_tokens == 100
    assert rows[""].cost_usd == Decimal("0.000120")  # 0.000045 + 0.000075


def test_unknown_model_counts_unpriced_not_zero_cost(hanbit: Tenant) -> None:
    with usage_rules(), with_tenant(hanbit), use_clock(FixedClock(NOON)):
        got = _record(principal(hanbit), model="mystery", usage=Usage(input=100, output=10))
        bucket = UsageBucket.objects.get()
    assert got == service.Recorded(cost_usd=None, unpriced=True)
    assert (bucket.requests, bucket.unpriced_requests) == (1, 1)
    assert (bucket.input_tokens, bucket.output_tokens) == (100, 10)  # 토큰은 센다
    assert bucket.cost_usd == Decimal("0")  # 비용은 더하지 않았다(0 으로 센 것이 아니다)


def test_record_is_never_blocked_by_a_limit(hanbit: Tenant) -> None:
    """`record` 는 이미 일어난 호출 — 한도를 넘어도 막지 않고 카운터만 올라간다."""
    with usage_rules(LLM), with_tenant(hanbit), use_clock(FixedClock(NOON)):
        who = principal(hanbit)
        for _ in range(5):
            _record(who)
        counter = UsageCounter.objects.get()
        bucket = UsageBucket.objects.get()
        with pytest.raises(UsageLimitExceeded):
            service.check(who, call_type="chat")
    assert (counter.used, bucket.requests) == (5, 5)


def test_check_reads_only_and_trips_at_the_limit(hanbit: Tenant) -> None:
    with usage_rules(LLM), with_tenant(hanbit), use_clock(FixedClock(NOON)):
        who = principal(hanbit)
        service.check(who, call_type="chat")
        service.check(who, call_type="chat")  # 읽기만 — 아무것도 쓰지 않는다
        assert UsageCounter.objects.count() == 0
        _record(who)
        service.check(who, call_type="chat")  # 1/2 → 다음 한 건은 된다
        _record(who)
        with pytest.raises(UsageLimitExceeded) as raised:
            service.check(who, call_type="chat")  # 2/2 → 다음은 넘는다
    assert raised.value.status == 429
    assert raised.value.retry_after == 43200  # 서울 낮 12시 → 자정까지 12시간
    assert raised.value.headers() == {"Retry-After": "43200"}


def test_rule_only_counts_matching_call_types(hanbit: Tenant) -> None:
    with usage_rules(LLM), with_tenant(hanbit), use_clock(FixedClock(NOON)):
        who = principal(hanbit)
        for _ in range(3):
            _record(who, call_type="other")
        service.check(who, call_type="chat")  # other 는 chat 규칙에 쌓이지 않았다
        assert UsageCounter.objects.count() == 0


@pytest.mark.parametrize(
    ("kwargs", "field"),
    [
        ({"call_type": ""}, "call_type"),
        ({"call_type": "x" * 65}, "call_type"),
        ({"model": ""}, "model"),
        ({"subject": "s" * 121}, "subject"),
        ({"usage": Usage(input=-1)}, "usage"),
    ],
)
def test_invalid_input_writes_nothing(
    hanbit: Tenant, kwargs: dict[str, object], field: str
) -> None:
    with usage_rules(LLM), with_tenant(hanbit), use_clock(FixedClock(NOON)):
        with pytest.raises(InvalidArgs) as raised:
            _record(principal(hanbit), **kwargs)
        assert raised.value.fields == {field: ["invalid"]}
        assert UsageBucket.objects.count() == 0
        assert UsageCounter.objects.count() == 0


def test_naive_time_is_rejected(hanbit: Tenant) -> None:
    from datetime import datetime

    with usage_rules(), with_tenant(hanbit), pytest.raises(InvalidArgs):
        _record(principal(hanbit), at=datetime(2026, 3, 10, 12, 0))


def test_principal_of_another_tenant_is_refused(hanbit: Tenant) -> None:
    other = Tenant.objects.create(slug="other", name="다른")
    with usage_rules(), with_tenant(hanbit), pytest.raises(NotPermitted):
        _record(principal(other))
    with with_tenant(hanbit):
        assert UsageBucket.objects.count() == 0


def test_outer_rollback_takes_the_record_with_it(hanbit: Tenant) -> None:
    from django.db import transaction

    with usage_rules(LLM), with_tenant(hanbit), use_clock(FixedClock(NOON)):

        class Boom(Exception):
            pass

        with pytest.raises(Boom), transaction.atomic():
            _record(principal(hanbit))
            raise Boom
        assert UsageBucket.objects.count() == 0
        assert UsageCounter.objects.count() == 0
