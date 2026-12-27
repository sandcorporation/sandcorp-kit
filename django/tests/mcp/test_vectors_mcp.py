"""`spec/vectors/mcp/2025-11-25/transport.json` 실행기 — MCP Streamable HTTP 전송·도구 호출.

데모 설정 위에 벡터의 자원·Origin 을 덮고, 키트 인가 서버가 서명한 토큰(시험 고정 키)으로 부른다.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest
from django.test import Client
from pydantic import BaseModel

from sandcorp_kit.auth.jwks import clear_jwks_caches
from sandcorp_kit.auth.models import FederatedSubject
from sandcorp_kit.auth.outbound import use_network
from sandcorp_kit.auth.testing import FakeIssuer, install_test_keys
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.errors import Rejected
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.outbound.testing import FakeNetwork
from sandcorp_kit.mcp import registry
from sandcorp_kit.mcp.registry import Tool, ToolContext
from sandcorp_kit.perm.models import Role, RoleAssignment
from tests.mcp_helpers import kit_token, mcp_settings
from tests.oauth import oauth_client
from tests.people import member
from tests.shared_rows import shared_fixture
from tests.vectors import Case, cases, load

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse as Response

VECTOR = load("mcp/2025-11-25/transport.json")
FIXTURES = VECTOR["fixtures"]
KEYS = {"method", "headers", "token", "body", "raw", "pad_bytes"}

pytestmark = pytest.mark.django_db


class _Args(BaseModel):
    n: int = 1


def _read(ctx: ToolContext, args: _Args) -> dict[str, int]:
    if args.n > 10:
        raise Rejected("too big", code="too_big")
    return {"n": args.n}


def _write(ctx: ToolContext, args: _Args) -> dict[str, int]:
    return {"n": args.n}


TOOLS = (
    Tool(
        name="read_thing",
        description="read",
        scope="thing.read",
        args=_Args,
        handler=_read,
        read_only=True,
    ),
    Tool(name="write_thing", description="write", scope="thing.write", args=_Args, handler=_write),
)


def _send(case: Case, tokens: dict[str, str]) -> Response:
    headers: dict[str, str] = dict(case["headers"])
    if case["token"] is not None:
        headers["Authorization"] = f"Bearer {tokens[case['token']]}"
    headers["X-Tenant"] = "hanbit"
    http = Client()
    if case["method"] != "POST":
        return http.generic(case["method"], "/mcp", headers=headers)
    body = case["raw"] if "raw" in case else json.dumps(case["body"])
    body += " " * case.get("pad_bytes", 0)
    return http.post("/mcp", body, content_type="application/json", headers=headers)


def _check_jsonrpc(expected: Any, actual: Any) -> None:  # Any: JSON
    if isinstance(expected, list):
        assert isinstance(actual, list) and len(actual) == len(expected), actual
        for one, got in zip(expected, actual, strict=True):
            _check_jsonrpc(one, got)
        return
    assert actual["jsonrpc"] == "2.0"
    assert actual["id"] == expected["id"], actual
    if "error_code" in expected:
        assert actual["error"]["code"] == expected["error_code"], actual
        if "error_data" in expected:
            assert actual["error"]["data"] == expected["error_data"], actual
    elif "tool_names" in expected:
        assert [t["name"] for t in actual["result"]["tools"]] == expected["tool_names"]
    elif "structured" in expected:
        result = actual["result"]
        assert result["isError"] is expected["is_error"]
        assert result["structuredContent"] == expected["structured"]
        assert result["content"][0]["type"] == "text"
    else:
        assert actual["result"] == expected["result"], actual


def _build() -> tuple[Tenant, Any, Any, Any]:  # Any: Membership·OAuth 클라이언트
    install_test_keys()
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛")
    everything = Role.objects.create(
        tenant=hanbit, key="all", name="all", scopes=FIXTURES["role_scopes"]
    )
    user = member(hanbit, "agent")
    RoleAssignment.objects.create(membership=user, role=everything)
    narrow = Role.objects.create(
        tenant=hanbit, key="narrow", name="narrow", scopes=FIXTURES["narrow_role_scopes"]
    )
    limited = member(hanbit, "limited")
    RoleAssignment.objects.create(membership=limited, role=narrow)
    app = oauth_client("claude", scopes=("thing.read", "thing.write"))
    for spec in FIXTURES["external_issuers"].values():
        for sub, one in ((spec["sub"], user), (FIXTURES["narrow_sub"], limited)):
            FederatedSubject.objects.create(
                iss=spec["iss"], sub=sub, user=one.user, created_at=now()
            )
    return hanbit, user, limited, app


world = shared_fixture(_build, name="world")


@pytest.mark.parametrize("case", cases(VECTOR, KEYS))
def test_mcp_transport(case: Case, world: tuple[Tenant, Any, Any, Any]) -> None:
    hanbit, user, limited, app = world
    server = FIXTURES["server"]
    mcp = {
        "RESOURCE": server["resource"],
        "ALLOWED_ORIGINS": server["allowed_origins"],
        "SERVER_NAME": server["name"],
        "SERVER_VERSION": server["version"],
    }
    network = FakeNetwork()
    outside: dict[str, FakeIssuer] = {}
    trusted = []
    for name, spec in FIXTURES["external_issuers"].items():
        outside[name] = FakeIssuer(
            spec["iss"], spec["jwks_uri"], audience=server["resource"], net=network
        )
        trusted.append(
            {k: spec[k] for k in ("iss", "jwks_uri", "scope_map")}
            | {"audience": server["resource"]}
        )
    clear_jwks_caches()
    with (
        mcp_settings(mcp, [server["resource"], FIXTURES["other_resource"]], trusted=trusted),
        registry.TOOLS.override({t.name: t for t in TOOLS}),
        use_network(network.network),
    ):
        tokens = {
            name: outside[spec["issuer"]].token(
                FIXTURES["narrow_sub"]
                if spec.get("narrow")
                else FIXTURES["external_issuers"][spec["issuer"]]["sub"],
                aud=spec["aud"],
                scope=spec["scope"],
            )
            if "issuer" in spec
            else kit_token(
                (limited if spec.get("narrow") else user).user,
                app,
                hanbit,
                scope=spec["scope"],
                resource=spec["aud"],
            )
            for name, spec in FIXTURES["tokens"].items()
        }
        response = _send(case, tokens)
    clear_jwks_caches()
    expect = case["expect"]
    assert response.status_code == expect["status"], response.content
    if expect["empty"]:
        assert response.content == b""
    if expect["kit_error"] is not None:
        assert response.json()["error"] == expect["kit_error"]
    if expect["www_authenticate"] is None:
        assert "WWW-Authenticate" not in response.headers
    else:
        assert expect["www_authenticate"] in response["WWW-Authenticate"]
    if expect["jsonrpc"] is not None:
        _check_jsonrpc(expect["jsonrpc"], response.json())
