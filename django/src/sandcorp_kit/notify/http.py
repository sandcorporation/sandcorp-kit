"""알림 HTTP(spec/openapi/notify.yaml, `ninja` extra).

`api.add_router("kit/notify/webhooks/", webhook_router())`.
"""

from __future__ import annotations

from typing import Any, Literal

from django.http import HttpRequest
from ninja import Router

from sandcorp_kit.core.api import KitOut, errors, kit_router, seal
from sandcorp_kit.notify.webhooks import receive_solapi

SOLAPI_PATH = "solapi/{str:endpoint_id}/"
# 본문과 서명 머리는 서비스가 순서대로 직접 본다(원본 바이트 HMAC, 머리가 없어도 400 이 아니라 401).
_SOLAPI_EXTRA: dict[str, Any] = {
    "parameters": [
        {"in": "header", "name": name, "required": required, "schema": {"type": "string"}}
        for name, required in (("X-Solapi-Signature", True), ("X-Solapi-Event-Name", False))
    ],
    "requestBody": {"required": True, "content": {"application/json": {}}},
}


class KitNotifyWebhookResult(KitOut):
    status: Literal["ok"]


def webhook_router() -> Router:
    """대행사 결과 웹훅(CSRF 면제 — 서명이 인증이다)."""
    routes = kit_router("kit-notify")

    @routes.post(
        SOLAPI_PATH,
        auth=None,
        throttle=[],
        response={200: KitNotifyWebhookResult, **errors(400, 401, 404)},
        operation_id="solapiWebhook",
        url_name="kit-notify-webhook-solapi",
        summary="Solapi 결과 웹훅",
        openapi_extra=_SOLAPI_EXTRA,
    )
    def solapi(request: HttpRequest, endpoint_id: str) -> dict[str, str]:
        signature = request.headers.get("X-Solapi-Signature", "")
        receive_solapi(endpoint_id, signature, lambda: request.body)
        return {"status": "ok"}

    return seal(routes, exempt=(SOLAPI_PATH,))
