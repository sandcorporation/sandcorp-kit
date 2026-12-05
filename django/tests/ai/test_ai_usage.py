"""ai × 사용량(M17 U05) — 요청 규칙 소비·옛 설정 키 점검·사용량 앱 점검·예산 응답.

한도·예약·정산·동시 예약은 `test_ai_run.py`, 벡터는 `test_vectors_*`, 데모 시나리오는
`example/tests/test_dashboard_ai.py`.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any, cast

import pytest
from django.apps import apps
from django.conf import settings
from django.core import checks
from django.http import HttpResponse
from django.test import RequestFactory, override_settings

from sandcorp_kit.ai import prompts, service
from sandcorp_kit.ai.checks import check_old_budget_keys, check_usage_app
from sandcorp_kit.ai.http import budget_json
from sandcorp_kit.ai.providers import FakeProvider
from sandcorp_kit.ai.slots import llm_provider
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.core.tenancy import set_request_principal
from sandcorp_kit.usage.middleware import UsageGuardMiddleware
from sandcorp_kit.usage.models import UsageCounter
from sandcorp_kit.usage.rules import Rule
from tests.usage_helpers import NOON, usage_rules

pytestmark = pytest.mark.django_db

WHO = Principal(iss="kit", sub="u1", kind="user", via="web", user_id="1")
PRICES = {"fake:main": {"input": 3, "output": 15}}
prompts.default_prompt(
    "test.usage", system="요약", template="{{ date }}", params={"max_tokens": 50}
)


@pytest.fixture
def hanbit() -> Iterator[Tenant]:
    tenant = Tenant.objects.create(slug="hanbit", name="한빛")
    with with_tenant(tenant), use_clock(FixedClock(NOON)):
        yield tenant


def _kit(**changes: object) -> dict[str, Any]:  # Any: 설정
    return {**cast(dict[str, Any], settings.SANDCORP_KIT), **changes}  # Any: 설정


def test_two_ai_calls_inside_a_counted_request_consume_the_ai_rule_twice(hanbit: Tenant) -> None:
    """미들웨어가 요청을 한 번 센 안에서 ai 호출이 둘이면 `ai.*` 요청 규칙은 2 소비된다 — 입구마다
    따로 센다(요청 한 번은 `edge` 규칙, 호출 둘은 `ai.*` 규칙)."""
    edge = Rule("edge.tenant.minute", limit=10, window="minute", entry="http", call_types=("edge",))
    calls = Rule("ai.tenant.minute", limit=10, window="minute", call_types=("ai.*",))
    fake = FakeProvider()
    config = {"HTTP": {"ROUTES": [{"prefix": "/edge", "call_type": "edge"}]}}

    def view(request: object) -> HttpResponse:
        for _ in range(2):
            service.run(WHO, "test.usage", variables={"date": "d"})
        return HttpResponse("ok")

    request = RequestFactory().get("/edge/x")
    set_request_principal(request, Principal(iss="kit", sub="u1", kind="user", via="web"))
    with (
        usage_rules(edge, calls, prices=PRICES, config=config),
        override_settings(
            SANDCORP_KIT=_kit(AI={"ROUTES": {"test.usage": ["fake:main"]}}),
        ),
        llm_provider.override({"fake": fake}),
    ):
        response = UsageGuardMiddleware(view)(request)
    assert response.status_code == 200 and len(fake.requests) == 2
    used = {c.rule_key: c.used for c in UsageCounter.objects.all()}
    assert used == {"edge.tenant.minute": 1, "ai.tenant.minute": 2}


def test_old_budget_keys_in_ai_settings_are_errors() -> None:
    old = {
        "PRICES": {"fake:main": {"input": 1, "output": 1}},
        "MONTHLY_LIMIT_KRW": 1000,
        "KRW_PER_USD": 1400,
        "BUDGET_TZ": "Asia/Seoul",
    }
    with override_settings(SANDCORP_KIT=_kit(AI={"ROUTES": {}, **old})):
        messages = check_old_budget_keys(None)
    assert [m.id for m in messages] == ["kit_ai.E301"] * 4
    assert all(isinstance(m, checks.Error) for m in messages)
    for key, message in zip(old, messages, strict=True):
        assert f"['AI']['{key}']" in message.msg
    with override_settings(SANDCORP_KIT=_kit(AI={"ROUTES": {}})):
        assert check_old_budget_keys(None) == []


def test_missing_usage_app_is_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    assert check_usage_app(None) == []
    monkeypatch.setattr(apps, "is_installed", lambda name: name != "sandcorp_kit.usage")
    [message] = check_usage_app(None)
    assert message.id == "kit_ai.E302" and isinstance(message, checks.Error)


def test_budget_response_has_usd_and_krw_only_with_display_rate(hanbit: Tenant) -> None:
    """`GET /kit/ai/budget` — 한도·사용·예약은 USD, `*_krw` 는 표시 환율이 있을 때만."""
    usage = cast(dict[str, Any], settings.SANDCORP_KIT["USAGE"])  # Any: 설정
    rules = [{"key": "ai.monthly.cost", "limit": 5_000_000}]
    UsageCounter.objects.create(
        rule_key="ai.monthly.cost", scope_key="-", window_key="2026-03", used=1_500_000,
        reserved=250_000,
    )  # fmt: skip
    with override_settings(SANDCORP_KIT=_kit(USAGE={**usage, "RULES": rules})):
        with_rate = budget_json()
    assert with_rate == {
        "month": "2026-03",
        "limit_usd": "5.000000",
        "spent_usd": "1.500000",
        "reserved_usd": "0.250000",
        "limit_krw": "7000",
        "spent_krw": "2100",
        "reserved_krw": "350",
    }
    without = {k: v for k, v in usage.items() if k != "DISPLAY_KRW_PER_USD"}
    with override_settings(SANDCORP_KIT=_kit(USAGE={**without, "RULES": rules})):
        assert budget_json() == {
            "month": "2026-03",
            "limit_usd": "5.000000",
            "spent_usd": "1.500000",
            "reserved_usd": "0.250000",
        }
