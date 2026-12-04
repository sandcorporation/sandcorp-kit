"""데모 시나리오 — 앱이 MCP 도구에서 검증된 토큰의 만료·클라이언트·원본 스코프를 읽어 답한다.

`ToolContext.access` 는 요청의 검증된 토큰, `ToolContext.state` 는 호출마다 새 사전이다.
"""

import pytest
from django.test import Client
from pydantic import BaseModel

from sandcorp_kit.auth.testing import install_test_keys
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.mcp.registry import TOOLS, Tool, ToolContext
from tests.mcp_helpers import kit_token, post, rpc
from tests.oauth import oauth_client
from tests.people import member

pytestmark = pytest.mark.django_db

MCP = "https://api.academy.test/mcp"


class NoArgs(BaseModel):
    pass


def token_info(ctx: ToolContext, args: NoArgs) -> dict[str, object]:
    assert ctx.access is not None
    ctx.state["answered"] = True
    return {
        "client_id": ctx.access.client_id,
        "expires_at": ctx.access.exp,
        "raw_scopes": sorted(ctx.access.raw_scopes),
        "host": None if ctx.request is None else ctx.request.get_host(),
    }


TOKEN_INFO = Tool(
    name="token_info",
    description="지금 연결의 토큰 정보를 돌려준다",
    scope="booking.read",
    args=NoArgs,
    handler=token_info,
    read_only=True,
)


def test_connector_asks_for_its_own_token_info() -> None:
    install_test_keys()
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛 수학학원")
    director = member(hanbit, "director", "owner")
    app = oauth_client("claude", scopes=("booking.read",))
    token = kit_token(director.user, app, hanbit, scope="booking.read", resource=MCP)
    claude = Client(headers={"X-Tenant": "hanbit"})
    call = rpc("tools/call", {"name": "token_info", "arguments": {}})
    with TOOLS.override({TOKEN_INFO.name: TOKEN_INFO}):
        reply = post(claude, call, token=token).json()["result"]
    info = reply["structuredContent"]
    assert reply["isError"] is False
    assert info["raw_scopes"] == ["booking.read"]
    assert info["client_id"] == app.client_id
    assert isinstance(info["expires_at"], int)
