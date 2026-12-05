"""`usage.import_buckets` — 옛 일 버킷 이식: 넣기만, 겹치면 통째 취소, 카운터는 불변."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import Conflict, InvalidArgs
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.usage import service
from sandcorp_kit.usage.bucket_import import BucketRow
from sandcorp_kit.usage.models import UsageBucket, UsageCounter
from tests.usage_helpers import usage_rules

pytestmark = pytest.mark.django_db

D1, D2 = date(2026, 1, 1), date(2026, 1, 2)


def _row(day: date = D1, model: str = "m", **kwargs: object) -> BucketRow:
    return BucketRow(date=day, call_type="chat", model=model, cost_usd=Decimal("10"), **kwargs)  # type: ignore[arg-type]


@pytest.fixture
def hanbit() -> Tenant:
    return Tenant.objects.create(slug="hanbit", name="한빛")


def test_import_marks_source_and_completeness(hanbit: Tenant) -> None:
    with usage_rules(), with_tenant(hanbit):
        got = service.import_buckets(
            [
                _row(),  # 비용만 — 토큰 0 은 「모름」
                _row(
                    D2,
                    requests=3,
                    input_tokens=1,
                    output_tokens=2,
                    cached_tokens=0,
                    unpriced_requests=1,
                ),
            ]
        )
        rows = {row.date: row for row in UsageBucket.objects.all()}
        assert got == 2 and UsageCounter.objects.count() == 0  # 카운터는 건드리지 않는다
    assert (rows[D1].source, rows[D1].complete, rows[D1].cost_usd) == ("import", False, Decimal(10))
    assert (rows[D1].requests, rows[D1].input_tokens) == (0, 0)
    assert (rows[D2].source, rows[D2].complete, rows[D2].requests) == ("import", True, 3)
    assert rows[D2].unpriced_requests == 1


def test_one_existing_key_cancels_the_whole_import(hanbit: Tenant) -> None:
    with usage_rules(), with_tenant(hanbit):
        service.import_buckets([_row(model="taken")])
        with pytest.raises(Conflict):
            service.import_buckets([_row(model="a"), _row(model="taken"), _row(model="b")])
        assert sorted(UsageBucket.objects.values_list("model", flat=True)) == ["taken"]


def test_duplicate_keys_inside_the_batch_cancel_it(hanbit: Tenant) -> None:
    with usage_rules(), with_tenant(hanbit):
        with pytest.raises(Conflict):
            service.import_buckets([_row(), _row()])
        assert UsageBucket.objects.count() == 0


def test_rows_on_or_after_the_cutover_and_bad_values_are_refused(hanbit: Tenant) -> None:
    with usage_rules(), with_tenant(hanbit):
        with pytest.raises(InvalidArgs):
            service.import_buckets([_row(D2)], before=D2)
        with pytest.raises(InvalidArgs):
            service.import_buckets([_row(requests=-1)])
        assert service.import_buckets([_row(D1)], before=D2) == 1


def test_import_is_tenant_scoped(hanbit: Tenant) -> None:
    other = Tenant.objects.create(slug="dasom", name="다솜")
    with usage_rules():
        with with_tenant(hanbit):
            service.import_buckets([_row()])
        with with_tenant(other):
            assert UsageBucket.objects.count() == 0
            service.import_buckets([_row()])  # 다른 테넌트의 같은 키는 충돌이 아니다
