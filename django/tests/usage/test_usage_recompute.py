"""`kit_usage recompute` — 버킷 비용 다시 계산: dry-run 쓰기 0, 카운터 불변, 수입 행 건너뜀."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from io import StringIO

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.usage import recompute, service
from sandcorp_kit.usage.bucket_import import BucketRow
from sandcorp_kit.usage.models import UsageBucket, UsageCounter
from sandcorp_kit.usage.rules import Rule
from sandcorp_kit.usage.values import Usage
from tests.usage_helpers import NOON, principal, usage_rules

pytestmark = pytest.mark.django_db

DAY = date(2026, 3, 10)
RULE = Rule("chat.tenant.day", limit=100, call_types=("chat",), entry="call")
OLD = {"fake:demo-small": {"input": "3", "output": "15", "cached": "0.3"}}
NEW = {"fake:demo-small": {"input": "6", "output": "30", "cached": "0.6"}}  # 단가가 두 배가 됐다


@pytest.fixture
def hanbit() -> Tenant:
    return Tenant.objects.create(slug="hanbit", name="한빛")


def _record(tenant: Tenant, times: int = 1, model: str = "fake:demo-small") -> None:
    with use_clock(FixedClock(NOON)), with_tenant(tenant):
        for _ in range(times):
            service.record(
                principal(tenant), call_type="chat", model=model, usage=Usage(input=100, output=50)
            )


def _cmd(*args: str) -> str:
    out = StringIO()
    call_command(
        "kit_usage", "recompute", "--from", "2026-03-10", "--to", "2026-03-10", *args, stdout=out
    )
    return out.getvalue()


def _snapshot() -> list[tuple[object, ...]]:
    return list(
        UsageBucket.objects.values_list(
            "cost_usd",
            "estimated_cost_usd",
            "input_tokens",
            "output_tokens",
            "requests",
            "unpriced_requests",
        )
    )


def _counters() -> list[tuple[str, int]]:
    return list(UsageCounter.objects.order_by("rule_key").values_list("rule_key", "used"))


def test_dry_run_writes_nothing_and_reports_the_difference(hanbit: Tenant) -> None:
    with usage_rules(RULE, prices=OLD):
        _record(hanbit, 2)
    with usage_rules(RULE, prices=NEW), with_tenant(hanbit):
        before = _snapshot()
        text = _cmd()
    with with_tenant(hanbit):
        assert _snapshot() == before
    assert "hanbit scanned=1 would_change=1 skipped_import=0" in text
    assert "delta_usd=0.002100 dry-run" in text  # 0.0021 → 0.0042


def test_apply_rewrites_cost_but_not_tokens_requests_estimates_or_counters(
    hanbit: Tenant,
) -> None:
    with usage_rules(RULE, prices=OLD):
        _record(hanbit, 3)
        with with_tenant(hanbit):
            counters_before = _counters()
            UsageBucket.objects.update(estimated_cost_usd=Decimal("0.5"))
    with usage_rules(RULE, prices=NEW), with_tenant(hanbit):
        text = _cmd("--apply")
        bucket = UsageBucket.objects.get()
        assert bucket.cost_usd == Decimal("0.006300")  # 토큰 합(300·150) × 새 단가
        assert (bucket.input_tokens, bucket.output_tokens, bucket.requests) == (300, 150, 3)
        assert bucket.estimated_cost_usd == Decimal("0.5")
        assert _counters() == counters_before  # 카운터는 그대로
    assert "updated=1 changed_since_read=0" in text


def test_unknown_model_becomes_unpriced_not_zero_cost(hanbit: Tenant) -> None:
    with usage_rules(RULE, prices=OLD):
        _record(hanbit, 2)
    with usage_rules(RULE, prices={}), with_tenant(hanbit):
        _cmd("--apply")
        bucket = UsageBucket.objects.get()
    assert (bucket.cost_usd, bucket.unpriced_requests) == (Decimal(0), 2)


def test_import_rows_and_incomplete_rows_are_skipped(hanbit: Tenant) -> None:
    with usage_rules(RULE, prices=NEW), with_tenant(hanbit):
        service.import_buckets(
            [BucketRow(date=DAY, call_type="chat", model="fake:demo-small", cost_usd=Decimal(10))]
        )
        before = _snapshot()
        text = _cmd("--apply")
        assert _snapshot() == before
        bucket = UsageBucket.objects.get()
    assert (bucket.cost_usd, bucket.input_tokens, bucket.source) == (Decimal(10), 0, "import")
    assert "skipped_import=1 delta_usd=0 updated=0" in text


def test_a_record_after_the_read_is_not_overwritten_and_is_reported(hanbit: Tenant) -> None:
    with usage_rules(RULE, prices=OLD):
        _record(hanbit, 1)
    with usage_rules(RULE, prices=NEW):
        with with_tenant(hanbit):
            computed = recompute.plan(DAY, DAY)
        _record(hanbit, 1)  # 읽은 뒤에 record 가 더했다
        with with_tenant(hanbit):
            done = recompute.apply(computed)
            bucket = UsageBucket.objects.get()
        assert (done.updated, done.changed_since_read) == (0, 1)
        assert bucket.cost_usd == Decimal(
            "0.003150"
        )  # 옛 0.00105 + 새 단가 호출 0.0021 — 덮지 않았다
        with with_tenant(hanbit):
            again = recompute.apply(recompute.plan(DAY, DAY))  # 다시 돌리면 된다
            assert again.updated == 1
            assert UsageBucket.objects.get().cost_usd == Decimal("0.004200")  # 토큰 합 × 새 단가


def test_tenants_are_isolated_and_bad_dates_are_refused(hanbit: Tenant) -> None:
    other = Tenant.objects.create(slug="dasom", name="다솜")
    with usage_rules(RULE, prices=OLD):
        _record(hanbit)
        _record(other)
    with usage_rules(RULE, prices=NEW):
        _cmd("--tenant", "hanbit", "--apply")
        with with_tenant(other):
            assert UsageBucket.objects.get().cost_usd == Decimal("0.001050")  # 그대로
        with with_tenant(hanbit):
            assert UsageBucket.objects.get().cost_usd == Decimal("0.002100")
        with pytest.raises(CommandError):
            call_command("kit_usage", "recompute", "--from", "2026-03-11", "--to", "2026-03-10")
