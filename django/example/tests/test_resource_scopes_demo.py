"""데모 시나리오 — 본사 IdP 로 붙는 MCP 클라이언트가 청할 스코프를 알아내고, 본사 명단에서
빠진 강사는 다음 요청부터 막힌다(#210).
"""

import copy
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import cast

import pytest
from django.conf import settings
from django.contrib.auth.models import Group, User
from django.test import Client, override_settings

from sandcorp_kit.auth.jwks import clear_jwks_caches
from sandcorp_kit.auth.outbound import use_network
from sandcorp_kit.auth.testing import FakeIssuer
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.models import Tenant
from tests.mcp import post, rpc
from tests.people import member

pytestmark = pytest.mark.django_db

ISS = "https://idp.academy.test"
MCP = "https://api.academy.test/mcp"
API = "https://api.academy.test/api"


@pytest.fixture
def idp() -> Iterator[FakeIssuer]:
    issuer = FakeIssuer(ISS, ISS + "/.well-known/jwks.json", audience=API)
    issuer.tenant_claim = "academy"
    kit = copy.deepcopy(settings.SANDCORP_KIT)
    auth = cast(dict[str, object], kit["AUTH"])
    auth["MODES"] = ["resource_server"]
    auth["ON_FIRST_FEDERATED_LOGIN"] = "booking.federated.first_federated"
    auth["ALLOW_FEDERATED_USER"] = "booking.federated.allow_federated"
    trusted = cast(list[dict[str, object]], auth["TRUSTED_ISSUERS"])[0]
    trusted["audience"] = MCP
    trusted["scope_map"] = {"academy:read": "booking.read", "academy:reply": "inquiry.reply"}
    trusted["scopes_supported"] = ["academy:read", "academy:reply"]
    clear_jwks_caches()
    clock = FixedClock(datetime(2026, 3, 1, 9, 0, tzinfo=UTC))
    with override_settings(SANDCORP_KIT=kit), use_network(issuer.network), use_clock(clock):
        yield issuer
    clear_jwks_caches()


def test_connector_learns_the_scopes_and_a_removed_teacher_is_refused(idp: FakeIssuer) -> None:
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛 수학학원")
    teacher: User = member(hanbit, "hq-9", "staff").user
    roster = Group.objects.create(name="head-office")
    teacher.groups.add(roster)
    http = Client(headers={"X-Tenant": "hanbit"})

    anonymous = post(http, rpc("ping"), token=None)
    assert 'scope="academy:read academy:reply"' in anonymous["WWW-Authenticate"]
    metadata = http.get("/.well-known/oauth-protected-resource/mcp").json()
    assert metadata["scopes_supported"] == ["academy:read", "academy:reply"]

    token = idp.token("hq-9", aud=MCP, scope="academy:read")
    reply = rpc("tools/call", {"name": "reply_inquiry", "arguments": {"inquiry": 1, "body": "네"}})
    refused = post(http, reply, token=token)
    assert refused.status_code == 403
    assert 'scope="academy:reply"' in refused["WWW-Authenticate"]  # 본사가 아는 이름
    assert post(http, rpc("ping"), token=token).status_code == 200

    teacher.groups.remove(roster)
    assert post(http, rpc("ping"), token=token).status_code == 403
