"""시작 점검 `kit_usage.E002`(캐시 길)·`E003`(HTTP 경로 표)."""

from __future__ import annotations

import pytest
from django.test import override_settings

from sandcorp_kit.core.errors import KitConfigError
from sandcorp_kit.usage import routes
from sandcorp_kit.usage.checks import check_requests_backend, check_routes
from tests.usage_helpers import usage_rules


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
