"""메일함 HTTP(spec/openapi/mailbox.yaml, `ninja` extra).

`api.add_router("kit/mailbox/", router(<요청 → 주체>))`.

| 길 | 뜻 |
|---|---|
| `GET ""`(`kit/mailbox/`) | 연결 목록 — `mailbox.read`·문맥 테넌트 줄만 → 200 `{connections}` |
| `POST connect/` | 연결 시작 `{provider}` — `mailbox.manage`·세션 CSRF → 200 `{authorize_url}` |
| `POST <id>/reconnect/` | 다시 연결 시작(같은 계정만) — connect 와 같다 → 200 `{authorize_url}` |
| `POST <id>/extend/` | 범위 늘리기 시작(`Mail.Read`, Microsoft 줄만) → 200 `{authorize_url}` |
| `POST <id>/disconnect/` | 끊기 — `mailbox.manage`·세션 CSRF → 200 `{id, status}` |
| `GET oauth/callback/` | 공급자가 브라우저를 돌려보내는 콜백(하나) → 302 `RETURN_URL?mailbox=…` |

콜백은 세션 쿠키로 오는 브라우저 요청이라 `auth=None` 이고 테넌트는 state 줄에서만 읽는다.
이유 코드는 `RETURN_URL` 질의로만 나가고 공급자 오류 본문은 어디에도 없다.
"""

from __future__ import annotations

from typing import Literal

from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from ninja import Router
from pydantic import ConfigDict

from sandcorp_kit.core.api import (
    TENANT_HEADER,
    JsonBody,
    KitIn,
    KitOut,
    PrincipalOf,
    errors,
    headers,
    kit_router,
    object_body,
    seal,
)
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.core.tenancy import session_principal
from sandcorp_kit.mailbox import service
from sandcorp_kit.mailbox.models import SCOPE_MANAGE, SCOPE_READ
from sandcorp_kit.perm.check import require

CALLBACK_PATH = "oauth/callback/"


class KitMailboxConnectIn(KitIn):
    model_config = ConfigDict(extra="forbid")

    provider: Literal["microsoft", "google"]


class KitMailboxConnection(KitOut):
    id: str
    provider: str
    address: str
    status: str
    reason: str
    scopes: list[str]


class KitMailboxConnections(KitOut):
    connections: list[KitMailboxConnection]


class KitMailboxAuthorize(KitOut):
    authorize_url: str


class KitMailboxDisconnected(KitOut):
    id: str
    status: str


def router(principal_of: PrincipalOf) -> Router:
    routes = kit_router("kit-mailbox")

    def manager(request: HttpRequest) -> Principal:
        """입력보다 먼저 — 입력 오류가 스코프 없음을 가리지 않는다."""
        principal = principal_of(request)
        require(principal, SCOPE_MANAGE)
        return principal

    def reader(request: HttpRequest) -> Principal:
        principal = principal_of(request)
        require(principal, SCOPE_READ)
        return principal

    @routes.get(
        "",
        auth=reader,
        throttle=[],
        response={200: KitMailboxConnections, **errors(401, 403)},
        operation_id="listMailboxConnections",
        url_name="kit-mailbox-list",
        summary="메일함 연결 목록",
        openapi_extra=headers(TENANT_HEADER),
    )
    def list_connections(request: HttpRequest) -> dict[str, object]:
        lines = service.list_connections(principal_of(request))
        return {
            "connections": [
                {
                    "id": str(line.pk),
                    "provider": line.provider,
                    "address": line.address,
                    "status": line.status,
                    "reason": line.reason,
                    "scopes": list(line.scopes),
                }
                for line in lines
            ]
        }

    @routes.post(
        "connect/",
        auth=manager,
        throttle=[],
        response={200: KitMailboxAuthorize, **errors(400, 401, 403, 501)},
        operation_id="connectMailbox",
        url_name="kit-mailbox-connect",
        summary="메일함 연결 시작",
        openapi_extra=headers(TENANT_HEADER),
    )
    def connect(
        request: HttpRequest, payload: JsonBody[KitMailboxConnectIn] = object_body()
    ) -> dict[str, str]:
        url = service.start_connect(
            principal_of(request),
            session_key=request.session.session_key,
            provider=payload.provider,
        )
        return {"authorize_url": url}

    @routes.post(
        "{connection_id}/reconnect/",
        auth=manager,
        throttle=[],
        response={200: KitMailboxAuthorize, **errors(400, 401, 403, 404, 501)},
        operation_id="reconnectMailbox",
        url_name="kit-mailbox-reconnect",
        summary="메일함 다시 연결 시작(같은 계정만)",
        openapi_extra=headers(TENANT_HEADER),
    )
    def reconnect(request: HttpRequest, connection_id: str) -> dict[str, str]:
        url = service.start_reconnect(
            principal_of(request),
            session_key=request.session.session_key,
            connection_id=connection_id,
        )
        return {"authorize_url": url}

    @routes.post(
        "{connection_id}/extend/",
        auth=manager,
        throttle=[],
        response={200: KitMailboxAuthorize, **errors(400, 401, 403, 404, 501)},
        operation_id="extendMailbox",
        url_name="kit-mailbox-extend",
        summary="메일함 범위 늘리기 시작(Mail.Read, 같은 계정만)",
        openapi_extra=headers(TENANT_HEADER),
    )
    def extend(request: HttpRequest, connection_id: str) -> dict[str, str]:
        url = service.start_extend(
            principal_of(request),
            session_key=request.session.session_key,
            connection_id=connection_id,
        )
        return {"authorize_url": url}

    @routes.post(
        "{connection_id}/disconnect/",
        auth=manager,
        throttle=[],
        response={200: KitMailboxDisconnected, **errors(401, 403, 404, 409)},
        operation_id="disconnectMailbox",
        url_name="kit-mailbox-disconnect",
        summary="메일함 끊기(토큰 지움 — Google 은 철회도)",
        openapi_extra=headers(TENANT_HEADER),
    )
    def disconnect(request: HttpRequest, connection_id: str) -> dict[str, str]:
        line = service.disconnect(principal_of(request), connection_id)
        return {"id": str(line.pk), "status": line.status}

    @routes.get(
        CALLBACK_PATH,
        auth=None,
        throttle=[],
        response={302: None, **errors(400)},
        operation_id="mailboxOAuthCallback",
        url_name="kit-mailbox-callback",
        summary="공급자 콜백 — 끝은 `RETURN_URL?mailbox=connected|error&reason=…`",
    )
    def callback(request: HttpRequest) -> HttpResponse:
        target = service.finish_callback(
            request.GET.dict(),
            session_key=request.session.session_key,
            principal_of=lambda: session_principal(request),
        )
        return HttpResponseRedirect(target)

    return seal(routes, exempt=(CALLBACK_PATH,), non_atomic=(CALLBACK_PATH,))
