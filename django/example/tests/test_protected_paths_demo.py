"""데모 시나리오 — 만료된 토큰을 들고 공개 점검 주소를 부르는 모니터.

`AUTH["PROTECTED_PATHS"] = ["/api", "/mcp"]` 이면 토큰은 그 경로에서만 읽는다. `/healthz` 는 오래된
Bearer 가 실려 와도 200, `/api`·`/mcp` 는 그대로 401.
"""

import copy
from datetime import UTC, datetime
from typing import cast

import pytest
from django.conf import settings
from django.test import Client, override_settings

from sandcorp_kit.auth.jwks import clear_jwks_caches
from sandcorp_kit.auth.outbound import use_network
from sandcorp_kit.auth.testing import FakeIssuer
from sandcorp_kit.core.clock import FixedClock, use_clock
from tests.mcp_helpers import post, rpc

pytestmark = pytest.mark.django_db


def test_stale_token_on_the_public_health_check_is_not_an_error() -> None:
    idp = FakeIssuer(
        "https://idp.academy.test",
        "https://idp.academy.test/.well-known/jwks.json",
        audience="https://api.academy.test/api",
        tenant_claim="academy",
    )
    kit = copy.deepcopy(settings.SANDCORP_KIT)
    cast(dict[str, object], kit["AUTH"])["PROTECTED_PATHS"] = ["/api", "/mcp"]
    clear_jwks_caches()
    clock = FixedClock(datetime(2026, 3, 1, 9, 0, tzinfo=UTC))
    with override_settings(SANDCORP_KIT=kit), use_network(idp.network), use_clock(clock):
        stale = {"Authorization": "Bearer " + idp.token("hq-7", lifetime=-3600)}
        monitor = Client()
        assert monitor.get("/healthz", headers=stale).status_code == 200
        assert monitor.get("/api/bookings", headers=stale).status_code == 401
        assert post(monitor, rpc("ping"), token=stale["Authorization"][7:]).status_code == 401
    clear_jwks_caches()
