"""MCP 시험 도우미 — 설정 덮어쓰기, 키트 발급 토큰, 시험 도구."""

from __future__ import annotations

import copy
import json
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, cast

from asgiref.sync import async_to_sync
from django.conf import settings
from django.contrib.auth.models import User
from django.test import AsyncClient, Client, override_settings

from sandcorp_kit.auth.issuer import lock_grant_version, mint_access_token
from sandcorp_kit.auth.models import OAuthClient
from sandcorp_kit.core.models import Tenant

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse as Response


MCP_RESOURCE = "https://api.academy.test/mcp"


def mcp_settings(
    mcp: Mapping[str, object],
    resources: list[str],
    *,
    trusted: list[dict[str, object]] | None = None,
) -> override_settings:
    """데모 설정의 `MCP` 를 바꾸고 `AUTH["RESOURCES"]` 를 `resources` 로. `trusted` 를 주면
    `TRUSTED_ISSUERS` 도 바꾼다."""
    kit = copy.deepcopy(settings.SANDCORP_KIT)
    kit["MCP"] = dict(mcp)
    auth = cast(dict[str, object], kit["AUTH"])
    auth["RESOURCES"] = resources
    if trusted is not None:
        auth["TRUSTED_ISSUERS"] = trusted
    return override_settings(SANDCORP_KIT=kit)


def base_mcp() -> dict[str, object]:
    """데모 설정의 `MCP` 사본 — 시험이 키를 더해 `mcp_settings` 에 넘긴다."""
    return dict(cast(Mapping[str, object], settings.SANDCORP_KIT["MCP"]))


def app_mcp(**extra: object) -> override_settings:
    """주체 해석기(`tests.mcp_principal`)를 켠 MCP 설정 — 토큰 없이 헤더로 주체를 정한다.

    `X-App-User`·`X-App-Scopes` 헤더가 주체·스코프이고 `extra` 는 `MCP` 설정에 더한다."""
    from tests.mcp_principal import RESOLVER

    return mcp_settings({**base_mcp(), "PRINCIPAL_RESOLVER": RESOLVER, **extra}, [MCP_RESOURCE])


def send_as(
    entry: str,
    body: object,
    scopes: str = "thing.read thing.write",
    user: str = "mina",
    **headers: str,
) -> Response:
    """`app_mcp` 문맥 안에서 `scopes` 를 가진 `user` 로 보낸다(테넌트 `hanbit`)."""
    base = {"X-Tenant": "hanbit", "X-App-User": user, "X-App-Scopes": scopes}
    return send(entry, body, **{**base, **headers})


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


# 같은 시험 표를 도는 두 입구 — `conftest.mcp_entry` 가 이 목록으로 매개변수를 만든다.
ENTRIES = ("sync", "async")
ENTRY_PATH = {"sync": "/mcp", "async": "/mcp/async"}  # 입구별 주소(`request.path`)


def send(
    entry: str,
    body: object,
    *,
    token: str | None = None,
    version: str = "2025-11-25",
    **headers: str,
) -> Response:
    """`entry`(`sync`·`async`) 입구로 보낸다. 같은 요청이면 같은 응답이어야 한다."""
    if entry == "sync":
        return post(Client(), body, token=token, version=version, **headers)
    return async_to_sync(_post_async)(body, token, version, headers)


async def _post_async(
    body: object, token: str | None, version: str, headers: Mapping[str, str]
) -> Response:
    extra = {"MCP-Protocol-Version": version, **headers}
    if token is not None:
        extra["Authorization"] = f"Bearer {token}"
    response = await AsyncClient().post(
        "/mcp/async", json.dumps(body), content_type="application/json", headers=extra
    )
    return cast("Response", response)
