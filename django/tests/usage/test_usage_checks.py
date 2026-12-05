"""시작 점검 `kit_usage.E002`(캐시 길)·`E003`(HTTP 경로 표)·`E005`(단가표)."""

from __future__ import annotations

import pytest
from django.test import override_settings

from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import KitConfigError
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.usage import routes, service
from sandcorp_kit.usage.checks import check_prices, check_requests_backend, check_routes
from sandcorp_kit.usage.values import Usage
from tests.usage_helpers import principal, usage_rules


@pytest.fixture
def hanbit() -> Tenant:
    return Tenant.objects.create(slug="hanbit", name="한빛")


def _e002(**settings: object) -> list[str]:
    with override_settings(**settings):
        return [str(m.id) for m in check_requests_backend(None)]


def test_db_backend_needs_nothing() -> None:
    with usage_rules():
        assert _e002() == []


@pytest.mark.parametrize("value", ["redis", "memcached", "", 3])
def test_unknown_backend_is_e002(value: object) -> None:
    with usage_rules(config={"REQUESTS_BACKEND": value}):
        assert _e002() == ["kit_usage.E002"]


def test_cache_backend_needs_a_shared_state_cache() -> None:
    with usage_rules(config={"REQUESTS_BACKEND": "cache"}):
        assert _e002(KIT_STATE_BACKEND="db") == ["kit_usage.E002"]
        assert _e002(KIT_STATE_BACKEND="redis") == []
        assert _e002(KIT_STATE_BACKEND="db", KIT_STATE_BACKENDS={"cache": "redis"}) == []
        assert _e002(KIT_STATE_BACKEND="memory", DEBUG=False) == ["kit_usage.E002"]
        assert _e002(KIT_STATE_BACKEND="memory", DEBUG=True) == []


def test_good_route_table_passes() -> None:
    table = {
        "ROUTES": [
            {
                "prefix": "/api/chat",
                "call_type": "chat",
                "keys": {"ip": "ip", "v": "header:X-Visitor-Id", "u": "user"},
            }
        ]
    }
    with usage_rules(config={"HTTP": table}):
        assert [str(m.id) for m in check_routes(None)] == []
        [route] = routes.routes()
    assert route.call_type == "chat"


@pytest.mark.parametrize(
    "entry",
    [
        "not a dict",
        {"call_type": "chat"},
        {"prefix": "api", "call_type": "chat"},
        {"prefix": "/api", "call_type": ""},
        {"prefix": "/api", "call_type": "chat", "extra": 1},
        {"prefix": "/api", "call_type": "chat", "keys": ["ip"]},
        {"prefix": "/api", "call_type": "chat", "keys": {"Bad": "ip"}},
        {"prefix": "/api", "call_type": "chat", "keys": {"ip": "remote"}},
        {"prefix": "/api", "call_type": "chat", "keys": {"h": "header:bad header"}},
    ],
)
def test_bad_route_entry_is_e003_and_routes_refuse_to_load(entry: object) -> None:
    with usage_rules(config={"HTTP": {"ROUTES": [entry]}}):
        assert {str(m.id) for m in check_routes(None)} == {"kit_usage.E003"}
        with pytest.raises(KitConfigError):
            routes.routes()


@pytest.mark.parametrize("http", ["x", {"ROUTES": "x"}, {"ROUTES": 5}])
def test_bad_route_section_is_e003(http: object) -> None:
    with usage_rules(config={"HTTP": http}):
        assert {str(m.id) for m in check_routes(None)} == {"kit_usage.E003"}


BAD_PRICES = [
    {"input": "-1", "output": "15"},
    {"input": "3", "output": "-0.5"},
    {"input": "3", "output": "15", "cached": "-3"},
    {"input": "NaN", "output": "15"},
    {"input": "3", "output": "Infinity"},
    {"input": "3", "output": "15", "cached": "-Infinity"},
    {"input": "abc", "output": "15"},
    {"output": "15"},
]


@pytest.mark.parametrize("row", BAD_PRICES)
@pytest.mark.django_db
def test_a_bad_price_is_e005_and_a_config_error_when_used(
    row: dict[str, str], hanbit: Tenant
) -> None:
    """단가는 세 칸 모두 유한한 0 이상 — 음수·NaN·무한대는 `used` 를 거꾸로 돌리므로 막는다."""
    with usage_rules(prices={"fake:bad": row}):
        assert [str(m.id) for m in check_prices(None)] == ["kit_usage.E005"]
        with with_tenant(hanbit), pytest.raises(KitConfigError):
            service.record(
                principal(hanbit), call_type="chat", model="fake:bad", usage=Usage(input=1000)
            )


def test_good_prices_pass_e005() -> None:
    with usage_rules(
        prices={"a": {"input": "0", "output": "0"}, "b": {"input": 3, "output": 15.5}}
    ):
        assert check_prices(None) == []
