"""데모 시나리오 — 본사 IdP 로 붙는 MCP 클라이언트가 청할 스코프를 알아내고, 본사 명단에서
빠진 강사는 다음 요청부터 막힌다(#210).
"""

import copy
import urllib.parse
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import cast

import pytest
from django.conf import settings
from django.contrib.auth.models import Group, User
from django.core import checks
from django.test import Client, override_settings

from sandcorp_kit.auth import cimd
from sandcorp_kit.auth.jwks import clear_jwks_caches
from sandcorp_kit.auth.outbound import use_network
from sandcorp_kit.auth.testing import FakeIssuer, install_test_keys, pkce_pair, recorded_cimd
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.models import Tenant
from tests.mcp_helpers import post, rpc
from tests.oauth import https, post_form, redirect_query, sign_in
from tests.people import member
from tests.vectors import VECTORS

pytestmark = pytest.mark.django_db

ISS = "https://idp.academy.test"
MCP = "https://api.academy.test/mcp"
API = "https://api.academy.test/api"
DOCUMENT = VECTORS / "auth/cimd/claude-ai.json"
CONNECTOR = "https://claude.ai/oauth/mcp-oauth-client-metadata"
CALLBACK = "https://claude.ai/api/mcp/auth_callback"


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


def test_mcp_connector_signs_in_with_every_advertised_scope() -> None:
    """키트 인가 서버: 커넥터(CIMD)가 자원이 알린 목록을 그대로 청해 로그인한다. 환불은
    `CIMD_SCOPES` 밖이라 빠지고, 남은 스코프로 도구를 부른다(#214)."""
    install_test_keys()
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛 수학학원")
    owner = member(hanbit, "owner", "owner")
    advertised = https().get("/.well-known/oauth-protected-resource/mcp").json()
    asked = " ".join(advertised["scopes_supported"])
    assert "payments.refund" in asked

    _, challenge = pkce_pair("m" * 43)
    params = {
        "response_type": "code",
        "client_id": CONNECTOR,
        "redirect_uri": CALLBACK,
        "scope": asked,
        "state": "st-1",
        "resource": MCP,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    with cimd.use_fetcher(recorded_cimd(DOCUMENT)):
        browser = sign_in(owner.user_id)
        url = "/oauth/authorize?" + urllib.parse.urlencode(params)
        assert browser.get(url).status_code == 200  # 동의 화면
        code = redirect_query(browser.post(url, {"decision": "allow"}))["code"]
        form = {
            "grant_type": "authorization_code",
            "client_id": CONNECTOR,
            "code": code,
            "redirect_uri": CALLBACK,
            "resource": MCP,
            "code_verifier": "m" * 43,
        }
        response = post_form(https(), "/oauth/token", form)
    assert response.status_code == 200, response.content
    tokens = response.json()
    assert tokens["scope"] == "booking.read booking.update inquiry.read inquiry.reply"
    called = post(
        Client(headers={"X-Tenant": "hanbit"}), rpc("tools/list"), token=tokens["access_token"]
    )
    assert called.status_code == 200


def test_a_mistyped_cimd_scope_setting_gives_the_connector_nothing() -> None:
    """`CIMD_SCOPES` 를 목록이 아닌 문자열로 쓰면 기동 점검이 막고, 점검을 지나도 커넥터는 `*` 를
    비롯해 아무 스코프도 얻지 못한다(#221)."""
    install_test_keys()
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛 수학학원")
    owner = member(hanbit, "owner", "owner")
    kit = copy.deepcopy(settings.SANDCORP_KIT)
    cast(dict[str, object], kit["AUTH"])["CIMD_SCOPES"] = "booking.*"
    _, challenge = pkce_pair("m" * 43)
    with override_settings(SANDCORP_KIT=kit), cimd.use_fetcher(recorded_cimd(DOCUMENT)):
        assert "kit_auth.E014" in {message.id for message in checks.run_checks()}
        browser = sign_in(owner.user_id)
        for scope in ("*", "booking.read"):
            params = {
                "response_type": "code",
                "client_id": CONNECTOR,
                "redirect_uri": CALLBACK,
                "scope": scope,
                "state": "st-2",
                "resource": MCP,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            }
            refused = browser.get("/oauth/authorize?" + urllib.parse.urlencode(params))
            assert redirect_query(refused)["error"] == "invalid_scope"
