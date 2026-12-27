"""MCP 서버 단위 시험 — 등록 규칙, 도구 목록 모양, 감사·보안 기록, 실패 처리."""

from __future__ import annotations

import copy
import io
from typing import TYPE_CHECKING, cast

import pytest
from django.conf import settings
from django.contrib.auth.models import User
from django.core.exceptions import ImproperlyConfigured
from django.core.management import CommandError, call_command
from django.test import Client, override_settings
from pydantic import BaseModel, SecretStr

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.auth.testing import install_test_keys
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.mcp.registry import TOOLS, Tool, ToolContext
from sandcorp_kit.perm.check import require
from sandcorp_kit.perm.models import Role, RoleAssignment
from tests.mcp_helpers import kit_token, post, rpc
from tests.oauth import oauth_client
from tests.people import member

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse as Response

pytestmark = pytest.mark.django_db

MCP = "https://api.academy.test/mcp"


class _Args(BaseModel):
    title: str = ""
    password: SecretStr = SecretStr("")


def _read(ctx: ToolContext, args: _Args) -> dict[str, object]:
    return {"title": args.title, "who": ctx.principal.via}


def _open_tenant() -> None:  # 업무 서비스 함수 자리
    Tenant.objects.create(slug="half-written", name="롤백돼야 한다")


def _boom(ctx: ToolContext, args: _Args) -> dict[str, object]:
    _open_tenant()
    raise RuntimeError("secret detail")


READ = Tool(
    name="t_read", description="r", scope="thing.read", args=_Args, handler=_read, read_only=True
)
BOOM = Tool(name="t_boom", description="b", scope="thing.read", args=_Args, handler=_boom)


@pytest.fixture
def token() -> str:
    install_test_keys()
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛")
    role = Role.objects.create(tenant=hanbit, key="all", name="all", scopes=["thing.read"])
    agent = member(hanbit, "agent")
    RoleAssignment.objects.create(membership=agent, role=role)
    app = oauth_client("claude", scopes=("thing.read", "thing.write"))
    return kit_token(agent.user, app, hanbit, scope="thing.read thing.write", resource=MCP)


def _post(token: str, body: object, **headers: str) -> Response:
    return post(Client(), body, token=token, **{"X-Tenant": "hanbit", **headers})


def _write_via_save(ctx: ToolContext, args: _Args) -> None:
    ctx.principal.save()  # type: ignore[attr-defined]


def _write_via_create(ctx: ToolContext, args: _Args) -> None:
    User.objects.create(username="x")


@pytest.mark.parametrize("handler", [_write_via_save, _write_via_create])
def test_write_tool_must_go_through_service(handler: object) -> None:
    entry = Tool(name="w", description="w", scope="thing.write", args=_Args, handler=handler)  # type: ignore[arg-type]
    with (
        pytest.raises(ImproperlyConfigured, match="서비스 함수"),
        TOOLS.override({entry.name: entry}),
    ):
        pass


@pytest.mark.parametrize(
    ("name", "scope"), [("bad name", "thing.read"), ("ok", "thing.*"), ("ok", "nodot")]
)
def test_register_rejects_bad_name_and_scope(name: str, scope: str) -> None:
    entry = Tool(name=name, description="x", scope=scope, args=_Args, handler=_read, read_only=True)
    with pytest.raises(ImproperlyConfigured), TOOLS.override({entry.name: entry}):
        pass


def test_tools_list_shape(token: str) -> None:
    with TOOLS.override({READ.name: READ}):
        listed = _post(token, rpc("tools/list")).json()
    entry = next(t for t in listed["result"]["tools"] if t["name"] == "t_read")
    assert entry["inputSchema"]["type"] == "object"
    assert entry["inputSchema"]["additionalProperties"] is False
    assert entry["annotations"] == {
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": False,
        "openWorldHint": False,
    }


def test_call_writes_one_audit_event_without_secret(token: str) -> None:
    args = {"title": "메모", "password": "hunter2-secret"}
    with TOOLS.override({READ.name: READ}):
        body = _post(token, rpc("tools/call", {"name": "t_read", "arguments": args})).json()
    assert body["result"]["structuredContent"] == {"title": "메모", "who": "mcp"}
    event = AuditEvent.objects.get(action="mcp.tool.called")
    assert event.via == "mcp"
    assert event.actor_kind == "user"
    assert event.meta["tool"] == "t_read"
    assert event.meta["outcome"] == "ok"
    assert isinstance(event.meta["ms"], int)
    assert "hunter2-secret" not in str(event.meta)
    assert event.meta["args"] == {"title": "메모", "password": "***"}


def test_invalid_args_audited_by_key_only(token: str) -> None:
    call = rpc("tools/call", {"name": "t_read", "arguments": {"title": 5, "password": "pw-123"}})
    with TOOLS.override({READ.name: READ}):
        body = _post(token, call).json()
    assert body["error"]["data"] == {"error": "invalid_args", "fields": {"title": ["invalid_args"]}}
    event = AuditEvent.objects.get(action="mcp.tool.called")
    assert event.meta["outcome"] == "invalid_args"
    assert event.meta["args"] == {"title": "***", "password": "***"}


def test_handler_crash_is_tool_error_without_detail(token: str) -> None:
    with TOOLS.override({BOOM.name: BOOM}):
        body = _post(token, rpc("tools/call", {"name": "t_boom", "arguments": {}})).json()
    result = body["result"]
    assert result["isError"] is True
    assert result["structuredContent"]["error"] == "internal_error"
    assert "secret detail" not in str(result)
    # 도구를 트랜잭션으로 감싸지 않는다 — 원자성은 서비스 함수 몫
    assert Tenant.objects.filter(slug="half-written").exists()
    event = AuditEvent.objects.get(action="mcp.tool.called")
    assert (event.meta["outcome"], event.meta["error"]) == ("tool_error", "internal_error")


def test_scope_denial_is_security_record(token: str) -> None:
    other = Tool(name="t_write", description="w", scope="thing.write", args=_Args, handler=_read)
    with TOOLS.override({other.name: other}):
        response = _post(token, rpc("tools/call", {"name": "t_write", "arguments": {}}))
    assert response.status_code == 200  # 토큰에는 thing.write 가 있고 역할이 막는다(#394)
    assert response.json()["result"]["isError"] is True
    denied = AuditEvent.objects.get(kind=AuditEvent.Kind.SECURITY, action="thing.write")
    assert denied.meta["tool"] == "t_write"
    assert denied.via == "mcp"
    assert not AuditEvent.objects.filter(action="mcp.tool.called").exists()


def test_origin_rejection_is_security_record(token: str) -> None:
    response = _post(token, rpc("ping"), Origin="https://evil.example")
    assert response.status_code == 403
    event = AuditEvent.objects.get(action="mcp.origin")
    assert event.meta == {"origin": "https://evil.example", "reason": "origin"}


def wrap_result(value: object) -> object:
    return {"wrapped": value}


def test_result_serializer_hook(token: str) -> None:
    kit = copy.deepcopy(settings.SANDCORP_KIT)
    cast(dict[str, object], kit["MCP"])["RESULT_SERIALIZER"] = "tests.mcp.test_mcp.wrap_result"
    with override_settings(SANDCORP_KIT=kit), TOOLS.override({READ.name: READ}):
        call = rpc("tools/call", {"name": "t_read", "arguments": {"title": "a"}})
        result = _post(token, call).json()["result"]
    assert result["structuredContent"] == {"wrapped": {"title": "a", "who": "mcp"}}


def test_kit_mcp_tools_table_and_check() -> None:
    out = io.StringIO()
    call_command("kit_mcp_tools", stdout=out)
    assert "list_bookings booking.read read ok" in out.getvalue()
    unregistered = Tool(
        name="t_odd", description="x", scope="odd.read", args=_Args, handler=_read, read_only=True
    )
    with TOOLS.override({unregistered.name: unregistered}):
        out = io.StringIO()
        call_command("kit_mcp_tools", stdout=out)
        assert "t_odd odd.read read unregistered" in out.getvalue()
        with pytest.raises(CommandError, match="t_odd"):
            call_command("kit_mcp_tools", "--check", stdout=io.StringIO())
    call_command("kit_mcp_tools", "--check", stdout=io.StringIO())


def _guarded(ctx: ToolContext, args: _Args) -> dict[str, object]:
    require(ctx.principal, "thing.other")  # 서비스 함수 안의 권한 검사 자리
    return {}


def test_denial_inside_service_keeps_security_record(token: str) -> None:
    guarded = Tool(
        name="t_guarded", description="g", scope="thing.read", args=_Args, handler=_guarded
    )
    with TOOLS.override({guarded.name: guarded}):
        body = _post(token, rpc("tools/call", {"name": "t_guarded", "arguments": {}})).json()
    assert body["result"]["structuredContent"]["error"] == "insufficient_scope"
    assert AuditEvent.objects.filter(kind=AuditEvent.Kind.SECURITY, action="thing.other").exists()
    event = AuditEvent.objects.get(action="mcp.tool.called")
    assert event.meta["outcome"] == "denied"
