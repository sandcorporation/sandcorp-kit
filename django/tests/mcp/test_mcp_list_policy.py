"""MCP 목록 정책 `MCP["LIST"]`(#129) — `tools/list` 만 바뀌고 `tools/call` 의 스코프 검사는 그대로.

입구마다: 단일·배치 `tools/list`, 스코프 없는 주체의 `initialize`·`ping`, 목록으로 본 도구를 스코프
부족 주체가 `tools/call`(단일 403·배치 안 -32003 + 보안 기록 1행), 틀린 값(좁게 닫고 알림·검사).
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import TYPE_CHECKING

import pytest
from django.core.checks import run_checks
from django.test import Client, override_settings
from pydantic import BaseModel

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.auth.testing import install_test_keys
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.signals import kit_ops_alert
from sandcorp_kit.mcp.registry import TOOLS, Tool, ToolContext
from sandcorp_kit.perm.models import Role, RoleAssignment
from tests.mcp_helpers import base_mcp, kit_token, mcp_settings, post, rpc, send
from tests.mcp_principal import RESOLVER
from tests.oauth import oauth_client
from tests.people import member

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse as Response

pytestmark = pytest.mark.django_db

MCP = "https://api.academy.test/mcp"
BATCH = {"MCP-Protocol-Version": "2025-03-26"}


class _Args(BaseModel):
    n: int = 0


def _ok(ctx: ToolContext, args: _Args) -> dict[str, object]:
    return {"n": args.n}


READ = Tool(name="t_read", description="r", scope="thing.read", args=_Args, handler=_ok)
WRITE = Tool(name="t_write", description="w", scope="thing.write", args=_Args, handler=_ok)


@pytest.fixture(autouse=True)
def tools() -> Iterator[None]:
    with TOOLS.override({READ.name: READ, WRITE.name: WRITE}):
        yield


@pytest.fixture
def hanbit() -> Tenant:
    return Tenant.objects.create(slug="hanbit", name="한빛")


def _policy(value: object | None) -> Callable[[], override_settings]:
    mcp = {**base_mcp(), "PRINCIPAL_RESOLVER": RESOLVER}
    if value is not None:
        mcp["LIST"] = value
    return lambda: mcp_settings(mcp, [MCP])


def _send(entry: str, body: object, scopes: str, **headers: str) -> Response:
    return send(
        entry,
        body,
        **{"X-Tenant": "hanbit", "X-App-User": "mina", "X-App-Scopes": scopes, **headers},
    )


def _names(response: Response) -> list[str]:
    """이 시험의 도구(`t_` 로 시작)만 — 데모 도구는 등록부에 같이 있다."""
    tools = response.json()["result"]["tools"]
    return sorted(t["name"] for t in tools if t["name"].startswith("t_"))


@pytest.mark.parametrize(
    ("value", "scopes", "expected"),
    [
        (None, "", []),  # 설정 없음 = 지금 동작
        ("visible", "", []),
        ("visible", "thing.read", ["t_read"]),
        ("all", "", ["t_read", "t_write"]),  # 스코프 없는 주체에게도 전체
        ("all", "thing.read", ["t_read", "t_write"]),
    ],
)
def test_tools_list_by_policy(
    mcp_entry: str, hanbit: Tenant, value: object, scopes: str, expected: list[str]
) -> None:
    with _policy(value)():
        single = _send(mcp_entry, rpc("tools/list"), scopes)
        batch = _send(mcp_entry, [rpc("tools/list", id_=1), rpc("ping", id_=2)], scopes, **BATCH)
    assert _names(single) == expected
    listing, ping = batch.json()
    assert [t["name"] for t in listing["result"]["tools"] if t["name"].startswith("t_")] == expected
    assert ping["result"] == {}


@pytest.mark.parametrize("value", [None, "visible", "all"])
def test_initialize_and_ping_do_not_depend_on_scopes_or_policy(
    mcp_entry: str, hanbit: Tenant, value: object
) -> None:
    with _policy(value)():
        assert _send(mcp_entry, rpc("initialize"), "").status_code == 200
        assert _send(mcp_entry, rpc("ping"), "").json()["result"] == {}


def test_call_scope_check_is_unchanged_under_all(mcp_entry: str, hanbit: Tenant) -> None:
    """목록에서 본 도구라도 스코프가 부족하면 `tools/call` 은 거부 — 보안 기록 1행."""
    call = rpc("tools/call", {"name": "t_write", "arguments": {}})
    with _policy("all")():
        assert "t_write" in _names(_send(mcp_entry, rpc("tools/list"), "thing.read"))
        single = _send(mcp_entry, call, "thing.read")
        assert single.status_code == 403
        data = single.json()["error"]["data"]
        assert data == {"error": "insufficient_scope", "scope": "thing.write"}
        assert "insufficient_scope" in single.headers["WWW-Authenticate"]
        assert AuditEvent.objects.filter(kind="security", action="thing.write").count() == 1
        batch = _send(
            mcp_entry,
            [call, rpc("tools/call", {"name": "t_read", "arguments": {}}, 2)],
            "thing.read",
            **BATCH,
        )
        denied, allowed = batch.json()
        assert denied["error"]["code"] == -32003 and allowed["result"]["isError"] is False
        assert AuditEvent.objects.filter(kind="security", action="thing.write").count() == 2
        assert not AuditEvent.objects.filter(action="mcp.tool.called", target_id="t_write").exists()


def test_bad_value_closes_to_visible_with_alert_and_check(mcp_entry: str, hanbit: Tenant) -> None:
    alerts: list[object] = []

    def listen(**kwargs: object) -> None:
        alerts.append(kwargs["boundary"])

    kit_ops_alert.connect(listen)
    try:
        with _policy("everything")():
            listed = _send(mcp_entry, rpc("tools/list"), "thing.read")
            errors = [m.id for m in run_checks() if m.id == "kit_mcp.E004"]
    finally:
        kit_ops_alert.disconnect(listen)
    assert _names(listed) == ["t_read"]  # 가장 좁게 — 스코프로 거른다
    assert alerts == ["mcp-list"] and errors == ["kit_mcp.E004"]


def test_valid_values_pass_the_check() -> None:
    for value in (None, "visible", "all"):
        with _policy(value)():
            assert [m.id for m in run_checks() if m.id == "kit_mcp.E004"] == []


def test_kit_bearer_path_lists_all_without_scopes() -> None:
    """키트 토큰 경로에서도 같다 — 스코프가 한 개뿐인 토큰이 전체 목록을 본다."""
    install_test_keys()
    tenant = Tenant.objects.create(slug="hanbit", name="한빛")
    role = Role.objects.create(tenant=tenant, key="r", name="r", scopes=["thing.read"])
    agent = member(tenant, "agent")
    RoleAssignment.objects.create(membership=agent, role=role)
    app = oauth_client("claude", scopes=("thing.read",))
    token = kit_token(agent.user, app, tenant, scope="thing.read", resource=MCP)
    with mcp_settings({**base_mcp(), "LIST": "all"}, [MCP]):
        listed = post(Client(headers={"X-Tenant": "hanbit"}), rpc("tools/list"), token=token)
    assert _names(listed) == ["t_read", "t_write"]
