"""데모 시나리오 — 정산이 끝내 오지 않은 LLM 호출이 만료 작업으로 확정된다.

- 한빛이 호출 앞에 상한(비용 2달러)을 잡는다 — 한 달 비용 한도(5달러) 안이라 통과하고, 같은 달
  세 번째 예약(합 6달러)은 거절된다. 다른 학원(다온)은 영향이 없다.
- 응답을 잃어 정산하지 않은 예약은 시한(15분) 뒤 `kit_usage expire` 가 예약액으로 확정한다 —
  `GET /kit/usage/summary` 의 `estimated_cost_usd` 로 보이고 실제 비용 `cost_usd` 는 그대로 0 이다.
- 정산한 예약은 실제 토큰·비용으로 쌓이고 만료가 건드리지 않는다.

외부 호출 없음 — fake.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from io import StringIO

import pytest
from django.core.management import call_command
from django.test import Client

from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.usage import service
from sandcorp_kit.usage.errors import UsageLimitExceeded
from sandcorp_kit.usage.models import UsageCounter, UsageReservation
from sandcorp_kit.usage.service import Amounts, Reservation, Usage
from tests.people import login, member

pytestmark = pytest.mark.django_db

NOON = datetime(2026, 3, 10, 3, 0, tzinfo=UTC)  # 서울 12:00
MODEL = "fake:demo-small"
TWO_DOLLARS = Amounts(requests=1, tokens=4000, cost_usd=Decimal("2"))
HANBIT = {"X-Tenant": "hanbit"}


def _system(tenant: Tenant) -> Principal:
    return Principal(iss="kit", sub="sys", kind="system", via="job", tenant_id=tenant.pk)


def _reserve(tenant: Tenant, call_type: str = "chat") -> Reservation:
    with with_tenant(tenant):
        return service.reserve(
            _system(tenant), call_type=call_type, model=MODEL, amounts=TWO_DOLLARS
        )


def test_an_unsettled_call_is_confirmed_by_the_expire_command_and_shows_in_the_summary() -> None:
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛")
    daon = Tenant.objects.create(slug="daon", name="다온")
    director: Client = login(member(hanbit, "director", "admin"))
    with use_clock(FixedClock(NOON)):
        settled = _reserve(hanbit)
        lost = _reserve(hanbit)
        with pytest.raises(UsageLimitExceeded) as raised:
            _reserve(hanbit, "summary.daily")  # 2 + 2 + 2 > 5
        assert raised.value.extra["rule"] == "llm.cost.month"
        _reserve(daon)  # 다른 학원은 자기 한도다
        with with_tenant(hanbit):
            assert service.settle(settled, Usage(input=1000, output=500)) is True
            held = UsageCounter.objects.get(rule_key="llm.cost.month")
            assert (held.used, held.reserved) == (10_500, 2_000_000)

    with use_clock(FixedClock(NOON + timedelta(minutes=16))):
        out = StringIO()
        call_command("kit_usage", "expire", stdout=out)
        assert out.getvalue().splitlines() == [
            "daon expired=1 skipped=0 failed=0 mismatches=0",
            "hanbit expired=1 skipped=0 failed=0 mismatches=0",
        ]
        got = director.get("/kit/usage/summary", headers=HANBIT).json()["total"]
        # 정산한 호출은 실제 비용 0.0105 달러, 잃은 호출은 예약액 2 달러가 따로 보인다
        assert (got["requests"], Decimal(got["cost_usd"]), Decimal(got["estimated_cost_usd"])) == (
            2,
            Decimal("0.0105"),
            Decimal("2"),
        )
        counters = {c["rule"]: (c["used"], c["reserved"]) for c in _counters(director)}
        assert counters["llm.cost.month"] == (2_010_500, 0)
        with with_tenant(hanbit):
            assert service.settle(lost, Usage(input=1)) is False
            assert sorted(UsageReservation.objects.values_list("status", flat=True)) == [
                "expired",
                "settled",
            ]
    with with_tenant(daon):
        assert UsageReservation.objects.get().status == "expired"


def _counters(client: Client) -> list[dict[str, object]]:
    body = client.get("/kit/usage/limits", headers=HANBIT).json()
    return list(body["counters"])
