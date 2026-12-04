"""MCP `ToolContext` 의 `access`·`request`·`state` 칸(#124) — 입구마다 같은 칸을 본다."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest
from django.http import HttpRequest
from django.test import Client
from pydantic import BaseModel

from sandcorp_kit.auth.testing import install_test_keys
from sandcorp_kit.auth.tokens import AccessToken
from sandcorp_kit.core.clock import FixedClock
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.mcp import protocol
from sandcorp_kit.mcp.protocol import Session, handle
from sandcorp_kit.mcp.registry import TOOLS, Tool, ToolContext
from sandcorp_kit.perm.models import Role, RoleAssignment
from tests.mcp_helpers import kit_token, post, rpc
from tests.oauth import oauth_client
from tests.people import member

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse as Response

pytestmark = pytest.mark.django_db

MCP = "https://api.academy.test/mcp"
BATCH_VERSION = "2025-03-26"


class _Args(BaseModel):
    n: int = 0


def _look(ctx: ToolContext) -> dict[str, object]:
    return {
        "access_jti": None if ctx.access is None else ctx.access.jti,
        "access_client": None if ctx.access is None else ctx.access.client_id,
        "request_path": None if ctx.request is None else ctx.request.path,
        "state_before": dict(ctx.state),
    }


def _read(ctx: ToolContext, args: _Args) -> dict[str, object]:
    seen = _look(ctx)
    ctx.state["last_call"] = args.n  # 호출 하나의 결과를 적어 둔다
    return seen | {"state_after": dict(ctx.state)}


def _preview(ctx: ToolContext, args: _Args) -> dict[str, object]:
    seen = _look(ctx)
    ctx.state["from_preview"] = True
    return seen


def _write(ctx: ToolContext, args: _Args) -> dict[str, object]:
    return _look(ctx)


READ = Tool(
    name="t_read", description="r", scope="thing.read", args=_Args, handler=_read, read_only=True
)
CONFIRM = Tool(
    name="t_confirm",
    description="c",
    scope="thing.write",
    args=_Args,
    handler=_write,
    confirm=True,
    preview=_preview,
)
PROPOSE = Tool(
    name="t_propose",
    description="p",
    scope="thing.write",
    args=_Args,
    handler=_write,
    approval="human",
    action="thing.write",
)


@pytest.fixture
def token() -> str:
    install_test_keys()
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛")
    role = Role.objects.create(
        tenant=hanbit, key="all", name="all", scopes=["thing.read", "thing.write"]
    )
    agent = member(hanbit, "agent")
    RoleAssignment.objects.create(membership=agent, role=role)
    app = oauth_client("claude", scopes=("thing.read", "thing.write"))
    return kit_token(agent.user, app, hanbit, scope="thing.read thing.write", resource=MCP)


def _post(token: str, body: object, **headers: str) -> Response:
    return post(Client(), body, token=token, **{"X-Tenant": "hanbit", **headers})


def _call(name: str, n: int = 0, id_: int = 1, **extra: object) -> dict[str, object]:
    return rpc("tools/call", {"name": name, "arguments": {"n": n, **extra}}, id_)


def _structured(body: object) -> dict[str, object]:
    result: dict[str, object] = body["result"]["structuredContent"]  # type: ignore[index]
    return result


def test_handler_sees_token_request_and_empty_state(token: str) -> None:
    with TOOLS.override({READ.name: READ}):
        body = _post(token, _call("t_read", 7)).json()
    seen = _structured(body)
    assert seen["access_client"] is not None
    assert isinstance(seen["access_jti"], str)
    assert seen["request_path"] == "/mcp"
    assert seen["state_before"] == {}
    assert seen["state_after"] == {"last_call": 7}


def test_each_batch_call_gets_its_own_state(token: str) -> None:
    batch = [_call("t_read", 1, id_=1), _call("t_read", 2, id_=2)]
    with TOOLS.override({READ.name: READ}):
        body = _post(token, batch, **{"MCP-Protocol-Version": BATCH_VERSION}).json()
    first, second = (_structured(item) for item in body)
    assert first["state_before"] == second["state_before"] == {}  # 앞 호출의 기록이 새지 않는다
    assert first["state_after"] == {"last_call": 1}
    assert second["state_after"] == {"last_call": 2}
    assert first["access_jti"] == second["access_jti"]  # 요청 칸은 같은 요청의 것
    assert first["request_path"] == second["request_path"] == "/mcp"


def test_confirm_preview_and_execution_see_the_same_columns(token: str) -> None:
    with TOOLS.override({CONFIRM.name: CONFIRM}):
        asked = _structured(_post(token, _call("t_confirm", 3)).json())
        preview = asked["preview"]
        assert isinstance(preview, dict)
        assert preview["request_path"] == "/mcp" and preview["access_jti"] is not None
        assert preview["state_before"] == {}
        done = _structured(
            _post(token, _call("t_confirm", 3, confirm_token=asked["confirm_token"])).json()
        )
    assert done["access_jti"] is not None and done["request_path"] == "/mcp"
    assert done["state_before"] == {}  # 미리보기 호출이 적은 state 는 다음 호출에 없다


def test_proposal_path_gets_the_same_context(token: str, monkeypatch: pytest.MonkeyPatch) -> None:
    captured: list[ToolContext] = []

    def propose(entry: Tool, context: ToolContext, parsed: BaseModel) -> dict[str, object]:
        captured.append(context)
        return {"status": "pending_approval", "proposal_id": 1}

    monkeypatch.setattr(protocol, "_propose", propose)
    batch = [_call("t_propose", 1, id_=1), _call("t_propose", 2, id_=2)]
    with TOOLS.override({PROPOSE.name: PROPOSE}):
        _post(token, batch, **{"MCP-Protocol-Version": BATCH_VERSION})
    first, second = captured
    for context in captured:
        assert isinstance(context.access, AccessToken)
        assert isinstance(context.request, HttpRequest) and context.request.path == "/mcp"
    assert first.state == {} and second.state == {}
    assert first.state is not second.state


def test_four_field_construction_still_works() -> None:
    principal = Principal(iss="i", sub="s", kind="user", via="mcp")
    clock = FixedClock(datetime(2026, 3, 1, tzinfo=UTC))
    one = ToolContext(principal, None, clock, "r1")
    two = ToolContext(principal, None, clock, "r1")
    assert (one.access, one.request, one.state) == (None, None, {})
    assert one.state is not two.state
    assert "state" not in repr(one) and "access" not in repr(one)  # 토큰 정보를 찍지 않는다


def test_direct_handle_has_no_request_and_no_token() -> None:
    principal = Principal(
        iss="i", sub="s", kind="user", via="mcp", scopes=frozenset({"thing.read"})
    )
    context = ToolContext(principal, None, FixedClock(datetime(2026, 3, 1, tzinfo=UTC)), "r1")
    with TOOLS.override({READ.name: READ}):
        reply = handle(_call("t_read", 5), Session(context, "2025-11-25"))
    assert reply is not None
    seen = _structured(reply)
    assert (seen["access_jti"], seen["request_path"]) == (None, None)
    assert seen["state_before"] == {}


def test_no_token_never_reaches_a_tool(token: str) -> None:
    with TOOLS.override({READ.name: READ}):
        response = post(Client(), _call("t_read"), token=None, **{"X-Tenant": "hanbit"})
    assert response.status_code == 401
