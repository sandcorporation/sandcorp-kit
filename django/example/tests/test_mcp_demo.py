"""데모 시나리오 — claude.ai 커넥터가 MCP 로 학원 예약을 읽는다.

claude.ai(CIMD 녹화 문서) → 원장 동의 → `resource=…/mcp` 토큰 → initialize → tools/list →
`list_bookings`. `/api` 용 토큰은 MCP 에서 401, MCP 토큰은 `/api` 에서 401(토큰 전달 금지).
"""

from pathlib import Path

import pytest
from booking.models import Booking, Course, Student
from django.test import Client

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.auth import cimd
from sandcorp_kit.auth.testing import install_test_keys, pkce_pair, recorded_cimd
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Tenant
from tests.mcp import post, rpc
from tests.oauth import https, post_form, redirect_query
from tests.people import member

pytestmark = pytest.mark.django_db

CLAUDE = Path(__file__).resolve().parents[3] / "spec/vectors/auth/cimd/claude-ai.json"
CLAUDE_ID = "https://claude.ai/oauth/mcp-oauth-client-metadata"
CALLBACK = "https://claude.ai/api/mcp/auth_callback"
MCP = "https://api.academy.test/mcp"
API = "https://api.academy.test/api"


def _connect(browser: Client, resource: str, verifier: str) -> str:
    """claude.ai 가 authorize(동의) → token 으로 액세스 토큰을 받는다."""
    _, challenge = pkce_pair(verifier)
    params = {
        "response_type": "code",
        "client_id": CLAUDE_ID,
        "redirect_uri": CALLBACK,
        "scope": "booking.read",
        "state": "st-1",
        "resource": resource,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    query = "?" + "&".join(f"{k}={v}" for k, v in params.items())
    screen = browser.get("/oauth/authorize" + query)
    if screen.status_code == 200:  # 처음 연결이면 동의 화면
        screen = browser.post("/oauth/authorize" + query, {"decision": "allow"})
    form = {
        "grant_type": "authorization_code",
        "client_id": CLAUDE_ID,
        "code": redirect_query(screen)["code"],
        "redirect_uri": CALLBACK,
        "resource": resource,
        "code_verifier": verifier,
    }
    response = post_form(https(), "/oauth/token", form)
    assert response.status_code == 200, response.content
    token: str = response.json()["access_token"]
    return token


def test_claude_connector_lists_bookings_over_mcp() -> None:
    install_test_keys()
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛 수학학원")
    director = member(hanbit, "director", "owner")
    with with_tenant(hanbit):
        course = Course.objects.create(name="수학 1반")
        for n in (1, 2):
            Booking.objects.create(
                course=course,
                student=Student.objects.create(name=f"가상 학생 {n}", phone=f"010-0000-000{n}"),
            )
    browser = https(**{"X-Tenant": "hanbit"})
    browser.force_login(director.user)
    with cimd.use_fetcher(recorded_cimd(CLAUDE)):
        token = _connect(browser, MCP, "c" * 43)
        api_token = _connect(browser, API, "d" * 43)

    claude = Client(headers={"X-Tenant": "hanbit"})
    hello = post(claude, rpc("initialize", {"protocolVersion": "2025-11-25"}), token=token)
    assert hello.json()["result"]["serverInfo"]["name"] == "booking-settlement"
    assert post(claude, {"jsonrpc": "2.0", "method": "notifications/initialized"}, token=token)
    listed = post(claude, rpc("tools/list"), token=token).json()["result"]["tools"]
    assert [t["name"] for t in listed] == ["list_bookings"]
    assert listed[0]["annotations"]["readOnlyHint"] is True

    call = rpc("tools/call", {"name": "list_bookings", "arguments": {"q": "학생 2"}})
    result = post(claude, call, token=token, Origin="https://claude.ai").json()["result"]
    assert result["isError"] is False
    items = result["structuredContent"]["items"]
    assert [item["student__name"] for item in items] == ["가상 학생 2"]
    event = AuditEvent.objects.get(action="mcp.tool.called")
    assert (event.via, event.meta["tool"], event.meta["outcome"]) == ("mcp", "list_bookings", "ok")
    assert event.actor_sub == str(director.user_id)

    # 상태 값 밖의 인자는 버리지 않고 거부
    bad = rpc("tools/call", {"name": "list_bookings", "arguments": {"status": "paid"}})
    assert post(claude, bad, token=token).json()["error"]["data"]["error"] == "invalid_args"

    # 자원이 다른 토큰은 서로 쓰지 못한다
    assert post(claude, rpc("ping"), token=api_token).status_code == 401
    api = Client(headers={"X-Tenant": "hanbit", "Authorization": f"Bearer {token}"})
    assert api.get("/api/bookings").status_code == 401
    assert (
        api.get("/api/bookings", headers={"Authorization": f"Bearer {api_token}"}).status_code
        == 200
    )
