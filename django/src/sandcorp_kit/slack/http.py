"""Slack HTTP(spec/openapi/slack.yaml, `ninja` extra).

`api.add_router("kit/slack/", router(<요청 → 주체>))`.

| 길 | 뜻 |
|---|---|
| `POST interactivity/` | 단추 눌림 — 서명(v0·5분 창)이 인증. CSRF 없음. 200 빈 본문 · 400 · 401 |

본문은 `application/x-www-form-urlencoded` 의 `payload=<JSON>` 이다. 서명 검사에 원본
바이트가 필요해
본문 인자를 선언하지 않고 `request.body` 를 그대로 넘긴다.
"""

from __future__ import annotations

from typing import Any

from django.http import HttpRequest, HttpResponse
from ninja import Router

from sandcorp_kit.core.api import PrincipalOf, errors, kit_router, seal
from sandcorp_kit.slack import receive

INTERACTIVITY_PATH = "interactivity/"
# 서명 머리는 서비스가 본문과 함께 순서대로 본다(원본 바이트 HMAC) — 문서에는 머리 칸을 적는다.
_EXTRA: dict[str, Any] = {
    "parameters": [
        {"in": "header", "name": name, "required": True, "schema": {"type": "string"}}
        for name in ("X-Slack-Request-Timestamp", "X-Slack-Signature")
    ],
    "requestBody": {"required": True, "content": {"application/x-www-form-urlencoded": {}}},
}


def router(principal_of: PrincipalOf) -> Router:
    """`principal_of` 는 관리 길(뒤 티켓)이 쓴다 — 받기 길은 주체를 보지 않는다."""
    routes = kit_router("kit-slack")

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

    return seal(routes, exempt=(INTERACTIVITY_PATH,))
