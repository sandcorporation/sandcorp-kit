"""데모 시나리오 — 본사 IdP 토큰이 거절될 때 앱이 사유를 로그로 받는다(`ON_BEARER_REJECTED`).

만료된 토큰으로 예약 API 와 MCP 를 부르면 응답은 둘 다 평소의 401 `invalid_token` 이고, 앱 훅
(`booking.federated.log_rejection`)이 경로와 사유 코드만 로그에 남긴다. 토큰은 로그에 없다.
"""

import logging
from datetime import UTC, datetime

import pytest
from django.test import Client

from sandcorp_kit.auth.jwks import clear_jwks_caches
from sandcorp_kit.auth.outbound import use_network
from sandcorp_kit.auth.testing import FakeIssuer
from sandcorp_kit.core.clock import FixedClock, use_clock
from tests.mcp_helpers import post, rpc

pytestmark = pytest.mark.django_db

ISS = "https://idp.academy.test"
AUD = "https://api.academy.test/api"
MCP = "https://api.academy.test/mcp"


def test_expired_hq_token_is_logged_with_its_reason_on_api_and_mcp(
    caplog: pytest.LogCaptureFixture,
) -> None:
    idp = FakeIssuer(ISS, ISS + "/.well-known/jwks.json", audience=AUD, tenant_claim="academy")
    clear_jwks_caches()
    with use_clock(FixedClock(datetime(2026, 3, 1, 9, 0, tzinfo=UTC))), use_network(idp.network):
        api_token = idp.token("hq-7", scope="booking.read", tenant="hanbit", lifetime=-31)
        mcp_token = idp.token("hq-7", scope="booking.read", aud=MCP, lifetime=-31)
        with caplog.at_level(logging.INFO, logger="booking.auth"):
            api = Client().get("/api/bookings", headers={"Authorization": f"Bearer {api_token}"})
            mcp = post(Client(), rpc("ping"), token=mcp_token)
            anonymous = post(Client(), rpc("ping"), token=None)
    clear_jwks_caches()
    assert [r.status_code for r in (api, mcp, anonymous)] == [401, 401, 401]
    assert api.json()["error"] == mcp.json()["error"] == "invalid_token"
    assert [r.getMessage() for r in caplog.records if r.name == "booking.auth"] == [
        "bearer rejected: /api/bookings expired",
        "bearer rejected: /mcp expired",
        "bearer rejected: /mcp missing",
    ]
    assert api_token not in caplog.text and mcp_token not in caplog.text
