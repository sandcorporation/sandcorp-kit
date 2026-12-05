"""입구 MCP 도구 데코레이터 — 도구 핸들러를 `@usage_limited` 로 감싼다."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from django.test import Client
from pydantic import BaseModel

from sandcorp_kit.auth.testing import install_test_keys
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.mcp.registry import TOOLS, Tool, ToolContext
from sandcorp_kit.perm.models import Role, RoleAssignment
from sandcorp_kit.usage.guard import usage_limited
from sandcorp_kit.usage.models import UsageCounter
from sandcorp_kit.usage.rules import Rule
from tests.mcp_helpers import kit_token, post, rpc
from tests.oauth import oauth_client
from tests.people import member
from tests.usage_helpers import NOON, usage_rules

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse as Response

pytestmark = pytest.mark.django_db

MCP = "https://api.academy.test/mcp"


class _Args(BaseModel):
    n: int = 0


@usage_limited("mcp.ask")
def _ask(ctx: ToolContext, args: _Args) -> dict[str, object]:
    return {"n": args.n}


ASK = Tool(
    name="ask", description="a", scope="thing.read", args=_Args, handler=_ask, read_only=True
)
SUBJECT = Rule("mcp.subject.day", limit=2, scope="subject", entry="http", call_types=("mcp.ask",))


@pytest.fixture
def token() -> str:
    install_test_keys()
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛")
    role = Role.objects.create(tenant=hanbit, key="all", name="all", scopes=["thing.read"])
    agent = member(hanbit, "agent")
    RoleAssignment.objects.create(membership=agent, role=role)
    app = oauth_client("claude", scopes=("thing.read",))
    return kit_token(agent.user, app, hanbit, scope="thing.read", resource=MCP)


def _call(token: str, n: int) -> Response:
    body = rpc("tools/call", {"name": "ask", "arguments": {"n": n}}, n)
    return post(Client(), body, token=token, **{"X-Tenant": "hanbit"})


def test_mcp_tool_passes_then_returns_a_usage_limit_error_result(token: str) -> None:
    with usage_rules(SUBJECT), TOOLS.override({ASK.name: ASK}), use_clock(FixedClock(NOON)):
        first = _call(token, 1).json()["result"]
        second = _call(token, 2).json()["result"]
        over = _call(token, 3).json()["result"]
    assert first["structuredContent"] == {"n": 1} and not first.get("isError")
    assert second["structuredContent"] == {"n": 2}
    assert over["isError"] is True
    assert over["structuredContent"]["error"] == "usage_limit_exceeded"
    with with_tenant(Tenant.objects.get(slug="hanbit")):
        [counter] = UsageCounter.objects.all()
    assert counter.used == 2 and counter.scope_key.startswith("user:")  # 주체는 ToolContext 의 것
