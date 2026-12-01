"""MCP 시험 도우미 — 설정 덮어쓰기, 키트 발급 토큰, 시험 도구."""

from __future__ import annotations

import copy
import json
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, cast

from django.conf import settings
from django.contrib.auth.models import User
from django.test import Client, override_settings

from sandcorp_kit.auth.issuer import lock_grant_version, mint_access_token
from sandcorp_kit.auth.models import OAuthClient
from sandcorp_kit.core.models import Tenant

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse as Response


def mcp_settings(mcp: Mapping[str, object], resources: list[str]) -> override_settings:
    """데모 설정의 `MCP` 를 바꾸고 `AUTH["RESOURCES"]` 를 `resources` 로."""
    kit = copy.deepcopy(settings.SANDCORP_KIT)
    kit["MCP"] = dict(mcp)
    cast(dict[str, object], kit["AUTH"])["RESOURCES"] = resources
    return override_settings(SANDCORP_KIT=kit)


def kit_token(user: User, client: OAuthClient, tenant: Tenant, *, scope: str, resource: str) -> str:
    """키트 인가 서버가 발급했을 액세스 토큰(동의 화면 없이)."""
    return mint_access_token(
        user=user,
        client=client,
        tenant=tenant,
        scope=scope,
        resource=resource,
        grant_version=lock_grant_version(user.pk, client, tenant),
    )


def rpc(method: str, params: Mapping[str, object] | None = None, id_: int = 1) -> dict[str, Any]:
    message: dict[str, Any] = {"jsonrpc": "2.0", "id": id_, "method": method}
    if params is not None:
        message["params"] = dict(params)
    return message


def post(
    http: Client, body: object, *, token: str | None, version: str = "2025-11-25", **headers: str
) -> Response:
    extra = {"MCP-Protocol-Version": version, **headers}
    if token is not None:
        extra["Authorization"] = f"Bearer {token}"
    return http.post("/mcp", json.dumps(body), content_type="application/json", headers=extra)
