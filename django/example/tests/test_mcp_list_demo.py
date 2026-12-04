"""데모 시나리오 — 도구 스키마가 고정이어야 하는 클라이언트(`MCP["LIST"] = "all"`).

읽기 전용 토큰도 전체 도구 목록을 받지만(목록은 스코프와 무관), 쓰기 도구를 부르면 거부되고
보안 기록이 남는다. 기본(`visible`)은 부를 수 있는 도구만 보인다.
"""

import pytest
from booking.models import UPDATE_BOOKING
from django.test import Client

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.auth.testing import install_test_keys
from sandcorp_kit.core.models import Tenant
from tests.mcp_helpers import base_mcp, kit_token, mcp_settings, post, rpc
from tests.oauth import oauth_client
from tests.people import member

pytestmark = pytest.mark.django_db

MCP = "https://api.academy.test/mcp"


def test_read_only_token_sees_every_tool_but_cannot_call_writes() -> None:
    install_test_keys()
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛 수학학원")
    director = member(hanbit, "director", "owner")
    app = oauth_client("claude", scopes=("booking.read",))
    token = kit_token(director.user, app, hanbit, scope="booking.read", resource=MCP)
    claude = Client(headers={"X-Tenant": "hanbit"})
    update = rpc("tools/call", {"name": "update_booking", "arguments": {"id": 1}})

    def names() -> list[str]:
        tools = post(claude, rpc("tools/list"), token=token).json()["result"]["tools"]
        return [t["name"] for t in tools]

    assert names() == ["get_booking", "list_bookings"]  # 기본 — 쓰기 스코프가 없으면 숨는다
    with mcp_settings({**base_mcp(), "LIST": "all"}, [MCP]):
        assert names() == [
            "get_booking",
            "list_bookings",
            "refund_payment",
            "reply_inquiry",
            "update_booking",
        ]
        denied = post(claude, update, token=token)
    assert denied.status_code == 403
    assert denied.json()["error"]["data"] == {
        "error": "insufficient_scope",
        "scope": UPDATE_BOOKING,
    }
    assert AuditEvent.objects.filter(kind="security", action=UPDATE_BOOKING).count() == 1
