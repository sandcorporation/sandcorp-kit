"""역할이 막은 도구 호출(#394) — 토큰에 스코프가 있는데 역할에 없으면 챌린지 없는 도구 오류,
토큰에 없으면 전과 같은 403. 두 입구(동기·async)에서 같다."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from typing import TYPE_CHECKING

import pytest
from pydantic import BaseModel

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.auth.jwks import clear_jwks_caches
from sandcorp_kit.auth.models import FederatedSubject
from sandcorp_kit.auth.outbound import use_network
from sandcorp_kit.auth.testing import FakeIssuer, install_test_keys
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.models import Membership, Tenant
from sandcorp_kit.core.outbound.testing import FakeNetwork
from sandcorp_kit.mcp.protocol import ROLE_BLOCKED
from sandcorp_kit.mcp.registry import TOOLS, Tool, ToolContext
from sandcorp_kit.perm.check import require
from sandcorp_kit.perm.models import Role, RoleAssignment
from tests.mcp_call_audit import AUDITOR, RECORDER
from tests.mcp_helpers import (
    MCP_RESOURCE,
    app_mcp,
    base_mcp,
    kit_token,
    mcp_settings,
    rpc,
    send,
    send_as,
)
from tests.oauth import oauth_client
from tests.people import member

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse as Response

pytestmark = pytest.mark.django_db

BOTH = "thing.read thing.write"
HEADERS = {"X-Tenant": "hanbit"}
PRM = "https://api.academy.test/.well-known/oauth-protected-resource/mcp"
MAPPED = "https://mapped.example.test"
PLAIN = "https://plain.example.test"
SCOPE_MAP = {"design:read": "thing.read", "design:write": "thing.write", "admin": "*"}
ROLE_ANSWER: dict[str, object] = {
    "content": [{"type": "text", "text": ROLE_BLOCKED}],
    "structuredContent": {"error": "insufficient_scope", "message": ROLE_BLOCKED, "fields": {}},
    "isError": True,
}

RAN: list[str] = []


class _Args(BaseModel):
    n: int = 1


def _run(ctx: ToolContext, args: _Args) -> dict[str, int]:
    RAN.append("write_thing")
    return {"n": args.n}


def _preview(ctx: ToolContext, args: _Args) -> dict[str, int]:
    RAN.append("preview")
    return {"n": args.n}


def _inside(ctx: ToolContext, args: _Args) -> dict[str, int]:
    require(ctx.principal, "thing.write")
    return {"n": args.n}


WRITE = Tool(name="write_thing", description="w", scope="thing.write", args=_Args, handler=_run)
CONFIRM = Tool(
    name="confirm_thing",
    description="c",
    scope="thing.write",
    args=_Args,
    handler=_run,
    confirm=True,
    preview=_preview,
)
INSIDE = Tool(name="inside_thing", description="i", scope="thing.read", args=_Args, handler=_inside)


class World:
    def __init__(self) -> None:
        install_test_keys()
        self.tenant = Tenant.objects.create(slug="hanbit", name="한빛")
        self.role = Role.objects.create(
            tenant=self.tenant, key="desk-clerk", name="안내 데스크", scopes=["thing.read"]
        )
        self.membership: Membership = member(self.tenant, "mina")
        RoleAssignment.objects.create(membership=self.membership, role=self.role)
        self.client = oauth_client("claude", scopes=("thing.read", "thing.write"))
        for iss in (MAPPED, PLAIN):
            FederatedSubject.objects.create(
                iss=iss, sub="outside-user", user=self.membership.user, created_at=now()
            )
        net = FakeNetwork()
        self.network = net.network
        self.issuers = {
            iss: FakeIssuer(iss, f"{iss}/jwks.json", audience=MCP_RESOURCE, net=net)
            for iss in (MAPPED, PLAIN)
        }

    def allow(self, *scopes: str) -> None:
        self.role.scopes = list(scopes)
        self.role.save(update_fields=["scopes"])

    def token(self, scope: str = BOTH) -> str:
        return kit_token(
            self.membership.user, self.client, self.tenant, scope=scope, resource=MCP_RESOURCE
        )

    def outside(self, iss: str, scope: str) -> str:
        return self.issuers[iss].token("outside-user", aud=MCP_RESOURCE, scope=scope)


@pytest.fixture
def world() -> Iterator[World]:
    RAN.clear()
    RECORDER.reset()
    made = World()
    trusted: list[dict[str, object]] = [
        {"iss": iss, "jwks_uri": f"{iss}/jwks.json", "audience": MCP_RESOURCE}
        | ({"scope_map": SCOPE_MAP} if iss == MAPPED else {})
        for iss in (MAPPED, PLAIN)
    ]
    clear_jwks_caches()
    with (
        mcp_settings(base_mcp(), [MCP_RESOURCE], trusted=trusted),
        TOOLS.override({t.name: t for t in (WRITE, CONFIRM, INSIDE)}),
        use_network(made.network),
    ):
        yield made
    clear_jwks_caches()


def _tool(
    name: str = "write_thing", id_: int = 1, arguments: Mapping[str, object] | None = None
) -> dict[str, object]:
    return rpc("tools/call", {"name": name, "arguments": dict(arguments or {})}, id_)


def _security() -> list[tuple[str, object]]:
    rows = AuditEvent.objects.filter(kind=AuditEvent.Kind.SECURITY).order_by("id")
    return [(r.action, r.meta) for r in rows]


def _denial_record(tool: str = "write_thing") -> tuple[str, object]:
    return "thing.write", {"tool": tool, "via": "mcp", "outcome": "denied", "reason": "scope"}


def _assert_role_answer(response: Response) -> None:
    assert response.status_code == 200, response.content
    assert "WWW-Authenticate" not in response.headers
    assert response.json() == {"jsonrpc": "2.0", "id": 1, "result": ROLE_ANSWER}


def _assert_challenge(response: Response, name: str | None) -> None:
    """이 판 전의 403 그대로 — 상태·`WWW-Authenticate`·본문."""
    scope = "" if name is None else f'scope="{name}", '
    assert response.status_code == 403, response.content
    assert response["WWW-Authenticate"] == (
        f'Bearer error="insufficient_scope", {scope}resource_metadata="{PRM}"'
    )
    data = {"error": "insufficient_scope"} | ({} if name is None else {"scope": name})
    error = {"code": -32003, "message": "insufficient_scope", "data": data}
    assert response.json() == {"jsonrpc": "2.0", "id": 1, "error": error}


def test_role_block_is_a_tool_error_with_the_reason(mcp_entry: str, world: World) -> None:
    response = send(mcp_entry, _tool(), token=world.token(), **HEADERS)
    _assert_role_answer(response)
    assert RAN == []
    assert _security() == [_denial_record()]  # 지금 스코프 거부와 같은 보안 기록 하나
    assert not AuditEvent.objects.filter(action="mcp.tool.called").exists()
    for name in ("thing.write", "thing.read", "desk-clerk", "안내 데스크", "mina"):
        assert name not in ROLE_BLOCKED


def test_role_answer_has_the_shape_of_a_denial_inside_the_handler(world: World) -> None:
    inside = send("sync", _tool("inside_thing"), token=world.token(), **HEADERS).json()["result"]
    blocked = send("sync", _tool(), token=world.token(), **HEADERS).json()["result"]
    assert inside["isError"] is blocked["isError"] is True
    assert inside.keys() == blocked.keys()
    assert inside["structuredContent"].keys() == blocked["structuredContent"].keys()
    assert inside["structuredContent"]["error"] == blocked["structuredContent"]["error"]


@pytest.mark.parametrize("role", [("thing.read", "thing.write"), ("thing.read",)])
def test_token_without_the_scope_keeps_the_403(
    mcp_entry: str, world: World, role: tuple[str, ...]
) -> None:
    world.allow(*role)
    response = send(mcp_entry, _tool(), token=world.token("thing.read"), **HEADERS)
    _assert_challenge(response, "thing.write")
    assert RAN == []
    assert _security() == [_denial_record()]


@pytest.mark.parametrize(
    ("iss", "scope"),
    [
        pytest.param(MAPPED, "design:read design:write", id="scope-map"),
        pytest.param(MAPPED, "admin", id="scope-map-pattern"),
        pytest.param(PLAIN, BOTH, id="no-scope-map"),
        pytest.param(PLAIN, "thing.*", id="pattern-scope"),
    ],
)
def test_outside_issuer_token_with_the_scope_gets_the_reason(
    mcp_entry: str, world: World, iss: str, scope: str
) -> None:
    response = send(mcp_entry, _tool(), token=world.outside(iss, scope), **HEADERS)
    _assert_role_answer(response)
    assert RAN == []


@pytest.mark.parametrize("role", [("thing.read", "thing.write"), ("thing.read",)])
@pytest.mark.parametrize(
    ("iss", "scope", "named"),
    [
        pytest.param(MAPPED, "design:read", "design:write", id="scope-map"),
        pytest.param(PLAIN, "thing.read", "thing.write", id="no-scope-map"),
        # `scope_map` 이 없는 발급자의 바깥 이름은 키트 스코프로 옮겨지지 않는다
        pytest.param(PLAIN, "design:write", "thing.write", id="unmapped-outside-name"),
    ],
)
def test_outside_issuer_token_without_the_scope_keeps_the_403(
    mcp_entry: str, world: World, iss: str, scope: str, named: str, role: tuple[str, ...]
) -> None:
    world.allow(*role)
    response = send(mcp_entry, _tool(), token=world.outside(iss, scope), **HEADERS)
    _assert_challenge(response, named)
    assert RAN == []


def test_subject_without_a_tenant_keeps_the_403(mcp_entry: str, world: World) -> None:
    """테넌트가 없으면 역할을 본 적이 없다 — 테넌트를 골라 다시 동의받는 길을 막지 않는다."""
    response = send(mcp_entry, _tool(), token=world.outside(PLAIN, BOTH))
    _assert_challenge(response, "thing.write")


def test_app_resolver_keeps_the_403_even_with_a_token_on_the_request(
    mcp_entry: str, world: World
) -> None:
    with app_mcp():
        response = send_as(mcp_entry, _tool(), "thing.read", token=world.token())
    _assert_challenge(response, "thing.write")
    assert RAN == []


def test_batch_splits_calls_by_the_same_rule(mcp_entry: str, world: World) -> None:
    # 토큰은 thing.write 뿐, 역할은 thing.read 뿐 — 한 배치에 두 갈래가 함께 온다
    batch = [_tool(id_=1), _tool("inside_thing", id_=2), rpc("ping", id_=3)]
    token = world.token("thing.write")
    response = send(mcp_entry, batch, token=token, version="2025-03-26", **HEADERS)
    assert response.status_code == 200
    assert "WWW-Authenticate" not in response.headers
    by_role, by_token, ping = response.json()
    assert by_role == {"jsonrpc": "2.0", "id": 1, "result": ROLE_ANSWER}
    data = {"error": "insufficient_scope", "scope": "thing.read"}
    assert by_token["error"] == {"code": -32003, "message": "insufficient_scope", "data": data}
    assert ping["result"] == {}
    assert RAN == []


def test_narrowed_role_explains_and_widened_role_runs(mcp_entry: str, world: World) -> None:
    world.allow("thing.read", "thing.write")
    token = world.token()

    def call() -> Response:
        return send(mcp_entry, _tool(arguments={"n": 2}), token=token, **HEADERS)

    assert call().json()["result"]["isError"] is False
    world.allow("thing.read")
    _assert_role_answer(call())
    assert RAN == ["write_thing"]
    world.allow("thing.*")
    assert call().json()["result"]["structuredContent"] == {"n": 2}
    assert RAN == ["write_thing", "write_thing"]


@pytest.mark.parametrize(
    ("name", "arguments"),
    [
        pytest.param("write_thing", {"n": "x"}, id="bad-args"),
        pytest.param("confirm_thing", {}, id="confirm-preview"),
    ],
)
def test_role_block_comes_before_arguments_and_confirmation(
    world: World, name: str, arguments: dict[str, object]
) -> None:
    response = send("sync", _tool(name, arguments=arguments), token=world.token(), **HEADERS)
    _assert_role_answer(response)
    assert RAN == []


def test_call_audit_finishes_once_as_denied(mcp_entry: str, world: World) -> None:
    mcp = {**base_mcp(), "CALL_AUDIT": AUDITOR}
    with mcp_settings(mcp, [MCP_RESOURCE]):
        _assert_role_answer(send(mcp_entry, _tool(), token=world.token(), **HEADERS))
    assert [b.tool for b in RECORDER.begun] == ["write_thing"]
    assert [(f.outcome, f.code) for f in RECORDER.finished] == [("denied", "insufficient_scope")]
    assert _security() == [_denial_record()]
    assert not AuditEvent.objects.filter(action="mcp.tool.called").exists()
