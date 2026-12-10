"""Slack HTTP(spec/openapi/slack.yaml, `ninja` extra).

`api.add_router("kit/slack/", router(<요청 → 주체>))`.

| 길 | 뜻 |
|---|---|
| `POST install/` | 설치 시작 — `slack.manage`. `{authorize_url}` → 200 · 401 · 403 |
| `GET oauth/callback/` | 승인 뒤 브라우저 — state 줄이 테넌트. 302 `RETURN_URL?slack=…` |
| `POST disconnect/` | 연결 끊기 — `slack.manage` → 200 · 401 · 403 · 404 |
| `GET channels/` | 봇이 든 공개 채널 — `slack.read` → 200 `{channels}` · 401 · 403 · 404 |
| `POST interactivity/` | 단추 눌림 — 서명(v0·5분 창)이 인증. CSRF 없음. 200 빈 본문 · 400 · 401 |
| `POST events/` | Events API — 같은 서명. `challenge` 글 또는 빈 200 · 400 · 401 |

본문은 `application/x-www-form-urlencoded` 의 `payload=<JSON>` 이다. 서명 검사에 원본
바이트가 필요해
본문 인자를 선언하지 않고 `request.body` 를 그대로 넘긴다.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlencode

from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from ninja import Router

from sandcorp_kit.core.api import (
    TENANT_HEADER,
    KitOut,
    PrincipalOf,
    errors,
    headers,
    kit_router,
    seal,
)
from sandcorp_kit.core.redirect import safe_next
from sandcorp_kit.core.tenancy import request_principal
from sandcorp_kit.slack import conf, install, posting, receive, service

INTERACTIVITY_PATH = "interactivity/"
EVENTS_PATH = "events/"
CHANNELS_PATH = "channels/"
CALLBACK_PATH = "oauth/callback/"
DISCONNECT_PATH = "disconnect/"
# 서명 머리는 서비스가 본문과 함께 순서대로 본다(원본 바이트 HMAC) — 문서에는 머리 칸을 적는다.
_EXTRA: dict[str, Any] = {
    "parameters": [
        {"in": "header", "name": name, "required": True, "schema": {"type": "string"}}
        for name in ("X-Slack-Request-Timestamp", "X-Slack-Signature")
    ],
    "requestBody": {"required": True, "content": {"application/x-www-form-urlencoded": {}}},
}


class KitSlackAuthorize(KitOut):
    authorize_url: str


class KitSlackDisconnected(KitOut):
    status: str
    disconnected_at: str


class KitSlackChannel(KitOut):
    id: str
    name: str


class KitSlackChannels(KitOut):
    channels: list[KitSlackChannel]


def _return_to(**query: str) -> HttpResponseRedirect:
    """`RETURN_URL`(같은 사이트 경로만)에 결과를 붙여 보낸다."""
    base = safe_next(conf.return_url(), "/")
    joiner = "&" if "?" in base else "?"
    return HttpResponseRedirect(f"{base}{joiner}{urlencode(query)}")


def router(principal_of: PrincipalOf) -> Router:
    """`principal_of` 는 관리 길(설치 시작·연결 끊기)이 쓴다. 받기 길은 주체를 보지 않고, 콜백은
    요청의 세션 주체를 state 줄과 맞대어 본다."""
    routes = kit_router("kit-slack")

    @routes.post(
        "install/",
        auth=principal_of,
        throttle=[],
        response={200: KitSlackAuthorize, **errors(401, 403)},
        operation_id="startSlackInstall",
        url_name="kit-slack-install",
        summary="Slack 설치 시작",
        openapi_extra=headers(TENANT_HEADER),
    )
    def start_install(request: HttpRequest) -> dict[str, str]:
        return {"authorize_url": install.start(request.auth)}  # type: ignore[attr-defined]

    @routes.get(
        CALLBACK_PATH,
        auth=None,
        throttle=[],
        response={302: None},
        operation_id="finishSlackInstall",
        url_name="kit-slack-oauth-callback",
        summary="Slack 설치 승인 돌아오기",
        openapi_extra={
            "parameters": [
                {"in": "query", "name": name, "required": False, "schema": {"type": "string"}}
                for name in ("code", "state", "error")
            ]
        },
    )
    def finish_install(request: HttpRequest) -> HttpResponseRedirect:
        # 쿼리는 문자열 칸만 읽는다 — 테넌트·호스트·헤더는 보지 않는다(테넌트는 state 줄만).
        try:
            install.finish(
                state=request.GET.get("state", ""),
                code=request.GET.get("code", ""),
                error=request.GET.get("error", ""),
                who=request_principal(request),
            )
        except install.InstallRefused as refused:
            return _return_to(slack="error", reason=refused.reason)
        return _return_to(slack="connected")

    @routes.post(
        DISCONNECT_PATH,
        auth=principal_of,
        throttle=[],
        response={200: KitSlackDisconnected, **errors(401, 403, 404)},
        operation_id="disconnectSlack",
        url_name="kit-slack-disconnect",
        summary="Slack 연결 끊기",
        openapi_extra=headers(TENANT_HEADER),
    )
    def disconnect(request: HttpRequest) -> dict[str, object]:
        row = service.disconnect(request.auth)  # type: ignore[attr-defined]
        assert row.disconnected_at is not None
        return {"status": row.status, "disconnected_at": row.disconnected_at.isoformat()}

    @routes.get(
        CHANNELS_PATH,
        auth=principal_of,
        throttle=[],
        response={200: KitSlackChannels, **errors(401, 403, 404)},
        operation_id="listSlackChannels",
        url_name="kit-slack-channels",
        summary="Slack 채널 목록",
        openapi_extra=headers(TENANT_HEADER),
    )
    def channels(request: HttpRequest) -> dict[str, object]:
        found = posting.refresh_channels(request.auth)  # type: ignore[attr-defined]
        return {"channels": [{"id": item.id, "name": item.name} for item in found]}

    @routes.post(
        INTERACTIVITY_PATH,
        auth=None,
        throttle=[],
        response={200: None, **errors(400, 401)},
        operation_id="receiveSlackInteractivity",
        url_name="kit-slack-interactivity",
        summary="Slack 단추 눌림 받기",
        openapi_extra=_EXTRA,
    )
    def receive_interactivity(request: HttpRequest) -> HttpResponse:
        receive.interactivity(request.headers, request.body)
        return HttpResponse(status=200)

    @routes.post(
        EVENTS_PATH,
        auth=None,
        throttle=[],
        response={200: None, **errors(400, 401)},
        operation_id="receiveSlackEvents",
        url_name="kit-slack-events",
        summary="Slack 이벤트 받기",
        openapi_extra={
            **_EXTRA,
            "requestBody": {"required": True, "content": {"application/json": {}}},
        },
    )
    def receive_events(request: HttpRequest) -> HttpResponse:
        challenge = receive.events(request.headers, request.body)
        if challenge is None:
            return HttpResponse(status=200)
        return HttpResponse(challenge, content_type="text/plain")

    return seal(
        routes,
        exempt=(INTERACTIVITY_PATH, EVENTS_PATH, CALLBACK_PATH),
        # Slack 호출(콜백 교환·채널 목록·끊기의 토큰 폐기)을 DB 트랜잭션 안에 두지 않는다
        non_atomic=(CALLBACK_PATH, CHANNELS_PATH, DISCONNECT_PATH),
    )
