"""데모 시나리오 — 평면 스코프(`admin`·`login`)만 쓰는 본사 IdP 토큰으로 예약 API 와 MCP 를 부른다.

`TRUSTED_ISSUERS[i]["scope_map"]` 이 `admin` 을 `booking.*` 로 잇는다. `login` 은 그대로 남아
아무 도구도 못 연다.
"""

import copy
from datetime import UTC, datetime
from typing import cast

import pytest
from django.conf import settings
from django.test import Client, override_settings

from sandcorp_kit.auth.jwks import clear_jwks_caches
from sandcorp_kit.auth.models import FederatedSubject
from sandcorp_kit.auth.outbound import use_network
from sandcorp_kit.auth.testing import FakeIssuer
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.models import Tenant
from tests.mcp import post, rpc
from tests.people import member

pytestmark = pytest.mark.django_db

ISS = "https://idp.academy.test"
AUD = "https://api.academy.test/api"
MCP = "https://api.academy.test/mcp"


def test_flat_scope_idp_reaches_api_and_mcp_through_scope_map() -> None:
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛 수학학원")
    teacher = member(hanbit, "teacher", "staff")
    FederatedSubject.objects.create(
        iss=ISS, sub="hq-7", user=teacher.user, created_at=datetime.now(UTC)
    )
    idp = FakeIssuer(ISS, ISS + "/.well-known/jwks.json", audience=AUD, tenant_claim="academy")
    kit = copy.deepcopy(settings.SANDCORP_KIT)
    issuer = cast(list[dict[str, object]], cast(dict[str, object], kit["AUTH"])["TRUSTED_ISSUERS"])[
        0
    ]
    issuer["scope_map"] = {"admin": ["booking.*"]}
    clear_jwks_caches()
    clock = FixedClock(datetime(2026, 3, 1, 9, 0, tzinfo=UTC))
    with override_settings(SANDCORP_KIT=kit), use_network(idp.network), use_clock(clock):
        api = Client()
        admin = {"Authorization": "Bearer " + idp.token("hq-7", scope="admin", tenant="hanbit")}
        login = {"Authorization": "Bearer " + idp.token("hq-7", scope="login", tenant="hanbit")}
        assert api.get("/api/bookings", headers=admin).status_code == 200
        assert api.get("/api/bookings", headers=login).status_code == 403

        claude = Client(headers={"X-Tenant": "hanbit"})
        mcp_admin = idp.token("hq-7", scope="admin", aud=MCP)
        listed = post(claude, rpc("tools/list"), token=mcp_admin).json()["result"]["tools"]
        assert "list_bookings" in [t["name"] for t in listed]
        call = rpc("tools/call", {"name": "list_bookings", "arguments": {}})
        assert post(claude, call, token=mcp_admin).json()["result"]["isError"] is False
        mcp_login = idp.token("hq-7", scope="login", aud=MCP)
        assert post(claude, call, token=mcp_login).status_code == 403
    clear_jwks_caches()
