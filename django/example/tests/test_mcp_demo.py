"""데모 시나리오 — claude.ai 커넥터가 MCP 로 학원 예약을 읽는다.

claude.ai(CIMD 녹화 문서) → 원장 동의 → `resource=…/mcp` 토큰 → initialize → tools/list →
`list_bookings`. `/api` 용 토큰은 MCP 에서 401, MCP 토큰은 `/api` 에서 401(토큰 전달 금지).
"""

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from booking.models import Booking, Course, Student
from django.test import Client

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.auth import cimd
from sandcorp_kit.auth.models import OAuthClient
from sandcorp_kit.auth.testing import install_test_keys, pkce_pair, recorded_cimd
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.outbound.testing import FakeNetwork
from tests.mcp import post, rpc
from tests.oauth import auth_settings, https, post_form, redirect_query
from tests.people import member
from tests.vectors import VECTORS

pytestmark = pytest.mark.django_db

CLAUDE = VECTORS / "auth/cimd/claude-ai.json"
CLAUDE_ID = "https://claude.ai/oauth/mcp-oauth-client-metadata"
CALLBACK = "https://claude.ai/api/mcp/auth_callback"
MCP = "https://api.academy.test/mcp"
API = "https://api.academy.test/api"


def _connect(
    browser: Client,
    resource: str,
    verifier: str,
    scope: str = "booking.read",
    token_resource: str | None = None,
) -> str:
    """claude.ai 가 authorize(동의) → token 으로 액세스 토큰을 받는다. `token_resource` 가
    없으면 token 요청에 `resource` 를 싣지 않는다(RFC 8707 은 선택)."""
    _, challenge = pkce_pair(verifier)
    params = {
        "response_type": "code",
        "client_id": CLAUDE_ID,
        "redirect_uri": CALLBACK,
        "scope": scope,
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
        "code_verifier": verifier,
    }
    if token_resource is not None:
        form["resource"] = token_resource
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
        token = _connect(browser, MCP, "c" * 43, token_resource=MCP)
        api_token = _connect(browser, API, "d" * 43, token_resource=API)

    claude = Client(headers={"X-Tenant": "hanbit"})
    hello = post(claude, rpc("initialize", {"protocolVersion": "2025-11-25"}), token=token)
    assert hello.json()["result"]["serverInfo"]["name"] == "booking-settlement"
    assert post(claude, {"jsonrpc": "2.0", "method": "notifications/initialized"}, token=token)
    listed = post(claude, rpc("tools/list"), token=token).json()["result"]["tools"]
    assert [t["name"] for t in listed] == ["get_booking", "list_bookings"]  # 쓰기 스코프 없음
    assert all(t["annotations"]["readOnlyHint"] for t in listed)

    call = rpc("tools/call", {"name": "list_bookings", "arguments": {"q": "학생 2"}})
    result = post(claude, call, token=token, Origin="https://claude.ai").json()["result"]
    assert result["isError"] is False
    items = result["structuredContent"]["items"]
    assert [item["student__name"] for item in items] == ["가*****2"]
    event = AuditEvent.objects.get(action="mcp.tool.called")
    assert (event.via, event.meta["tool"], event.meta["outcome"]) == ("mcp", "list_bookings", "ok")
    assert event.actor_sub == str(director.user_id)

    # 허용 목록 밖 인자는 버리지 않고 거부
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


def _call(claude: Client, token: str, name: str, **arguments: object) -> dict[str, Any]:
    call = rpc("tools/call", {"name": name, "arguments": arguments})
    body: dict[str, Any] = post(claude, call, token=token).json()
    return body


def test_connector_that_omits_resource_on_token_still_gets_the_mcp_audience() -> None:
    """token 요청에 `resource` 가 없으면(RFC 8707 선택) authorize 때 묶인 자원이 `aud` 가 된다."""
    install_test_keys()
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛 수학학원")
    director = member(hanbit, "director", "owner")
    browser = https(**{"X-Tenant": "hanbit"})
    browser.force_login(director.user)
    with cimd.use_fetcher(recorded_cimd(CLAUDE)):
        token = _connect(browser, MCP, "f" * 43)

    claude = Client(headers={"X-Tenant": "hanbit"})
    listed = post(claude, rpc("tools/list"), token=token).json()["result"]["tools"]
    assert [t["name"] for t in listed] == ["get_booking", "list_bookings"]


def test_claude_pages_bookings_and_updates_memo_with_confirm() -> None:
    install_test_keys()
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛 수학학원")
    other = Tenant.objects.create(slug="dasom", name="다솜 영어학원")
    director = member(hanbit, "director", "owner")
    with with_tenant(hanbit):
        # 토큰에 booking.update_any 가 없으니 담당 강사 규칙이 걸린다 — 원장이 담당
        course = Course.objects.create(name="수학 1반", instructor=director)
        ids = [
            Booking.objects.create(
                course=course,
                student=Student.objects.create(name=f"가상 학생 {n}", phone=f"010-0000-000{n}"),
            ).pk
            for n in (1, 2, 3)
        ]
    with with_tenant(other):
        foreign = Booking.objects.create(
            course=Course.objects.create(name="영어 1반"),
            student=Student.objects.create(name="가상 학생 9", phone="010-0000-0009"),
        ).pk
    browser = https(**{"X-Tenant": "hanbit"})
    browser.force_login(director.user)
    with cimd.use_fetcher(recorded_cimd(CLAUDE)):
        token = _connect(
            browser, MCP, "e" * 43, scope="booking.read booking.update", token_resource=MCP
        )
    claude = Client(headers={"X-Tenant": "hanbit"})
    clock = FixedClock(datetime.now(UTC))

    with use_clock(clock):
        # keyset cursor 로 두 쪽
        first = _call(claude, token, "list_bookings", page_size=2)["result"]["structuredContent"]
        assert [row["id"] for row in first["items"]] == ids[:2]
        assert first["total"] == 3
        second = _call(claude, token, "list_bookings", page_size=2, cursor=first["next_cursor"])
        rest = second["result"]["structuredContent"]
        assert ([row["id"] for row in rest["items"]], rest["next_cursor"]) == (ids[2:], None)
        forged = _call(claude, token, "list_bookings", cursor=first["next_cursor"][:-2] + "xx")
        assert forged["result"]["structuredContent"]["error"] == "invalid_cursor"

        # 다른 학원 예약은 없는 것과 같다
        missing = _call(claude, token, "get_booking", id=foreign)["result"]
        assert missing["structuredContent"]["error"] == "not_found"

        # 상태·수업·금액은 허용 목록 밖
        for field, value in (("status", "confirmed"), ("course_id", 1), ("amount", 10000)):
            refused = _call(claude, token, "update_booking", id=ids[0], **{field: value})
            assert refused["error"]["data"]["fields"] == {field: ["invalid_args"]}

        # 메모·시간: 미리보기 → 확인 토큰 → 실행
        change = {"id": ids[0], "memo": "보강 요청", "starts_at": "2026-03-02T10:00:00+09:00"}
        asked = _call(claude, token, "update_booking", **change)["result"]["structuredContent"]
        assert asked["status"] == "confirm_required"
        assert asked["preview"]["changes"]["memo"] == {"from": "", "to": "보강 요청"}
        with with_tenant(hanbit):
            assert Booking.objects.get(pk=ids[0]).memo == ""  # 미리보기는 쓰지 않는다
        confirm = asked["confirm_token"]
        swapped = _call(
            claude, token, "update_booking", confirm_token=confirm, **change | {"memo": "x"}
        )
        assert swapped["result"]["structuredContent"]["error"] == "invalid_confirm_token"
        done = _call(claude, token, "update_booking", confirm_token=confirm, **change)["result"]
        assert done["isError"] is False, done
        assert done["structuredContent"]["memo"] == "보강 요청"
        again = _call(claude, token, "update_booking", confirm_token=confirm, **change)["result"]
        assert again["structuredContent"]["error"] == "invalid_confirm_token"

        late = _call(claude, token, "update_booking", **change | {"memo": "늦음"})
        clock.advance(301)
        expired = _call(
            claude,
            token,
            "update_booking",
            confirm_token=late["result"]["structuredContent"]["confirm_token"],
            **change | {"memo": "늦음"},
        )
        assert expired["result"]["structuredContent"]["error"] == "invalid_confirm_token"

    with with_tenant(hanbit):
        assert Booking.objects.get(pk=ids[0]).memo == "보강 요청"
    outcomes = list(
        AuditEvent.objects.filter(action="mcp.tool.called", target_id="update_booking")
        .order_by("at", "id")
        .values_list("meta__outcome", flat=True)
    )
    assert outcomes.count("confirm_issued") == 2
    assert outcomes.count("ok") == 1
    reasons = set(
        AuditEvent.objects.filter(action="mcp.confirm").values_list("meta__reason", flat=True)
    )
    assert reasons == {"args", "reused", "expired"}


def test_cimd_clients_stop_at_capacity_until_operator_raises_it() -> None:
    """CIMD 클라이언트 행 상한(#61) — 꽉 차면 새 커넥터는 거부·감사, 상한을 올리면 붙는다."""
    install_test_keys()
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛 수학학원")
    director = member(hanbit, "director", "owner")
    live = datetime.now(UTC) + timedelta(days=1)
    OAuthClient.objects.create(  # 아직 살아 있는 다른 CIMD 커넥터가 한 칸을 차지한다
        client_id="https://other.example/meta",
        name="other",
        type=OAuthClient.Type.PUBLIC,
        metadata_url="https://other.example/meta",
        metadata_expires_at=live,
        created_at=datetime.now(UTC),
    )
    browser = https(**{"X-Tenant": "hanbit"})
    browser.force_login(director.user)
    _, challenge = pkce_pair("c" * 43)
    params = {
        "response_type": "code",
        "client_id": CLAUDE_ID,
        "redirect_uri": CALLBACK,
        "scope": "booking.read",
        "state": "st-1",
        "resource": MCP,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    with cimd.use_fetcher(recorded_cimd(CLAUDE)):
        with auth_settings(CIMD_MAX_CLIENTS=1):
            assert browser.get("/oauth/authorize", params).status_code == 400
        assert not OAuthClient.objects.filter(client_id=CLAUDE_ID).exists()
        rejected = AuditEvent.objects.get(action="auth.cimd.rejected")
        assert rejected.meta["reason"] == "capacity"

        with auth_settings(CIMD_MAX_CLIENTS=2):
            token = _connect(browser, MCP, "c" * 43, token_resource=MCP)
    assert token
    assert OAuthClient.objects.filter(client_id=CLAUDE_ID).exists()


def test_connector_whose_metadata_host_is_private_never_gets_fetched() -> None:
    """관문(Y12) — 메타데이터 주소가 사설 IP 로 풀리는 커넥터는 연결 0·거부·보안 기록 `address`."""
    install_test_keys()
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛 수학학원")
    director = member(hanbit, "director", "owner")
    browser = https(**{"X-Tenant": "hanbit"})
    browser.force_login(director.user)
    _, challenge = pkce_pair("d" * 43)
    evil = "https://evil-connector.example/meta"
    net = FakeNetwork({"evil-connector.example": ["169.254.169.254"]})
    net.reply(evil, json={"client_id": evil, "redirect_uris": [CALLBACK]})
    params = {
        "response_type": "code",
        "client_id": evil,
        "redirect_uri": CALLBACK,
        "scope": "booking.read",
        "state": "st-1",
        "resource": MCP,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    with cimd.use_fetcher(cimd.SafeFetcher(net.public())):
        assert browser.get("/oauth/authorize", params).status_code == 400
    assert net.connections == []
    assert not OAuthClient.objects.filter(client_id=evil).exists()
    assert AuditEvent.objects.get(action="auth.cimd.rejected").meta["reason"] == "address"
