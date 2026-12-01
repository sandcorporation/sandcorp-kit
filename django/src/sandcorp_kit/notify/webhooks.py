"""결과 웹훅 `POST /kit/notify/webhooks/solapi/<endpoint_id>/`(notify.md 「결과 웹훅」).

웹훅 본문은 「다시 조회하라」는 신호일 뿐이다. 상태·대체 발송은 대행사 조회(`status`)로만 정한다.
① 서명(`X-Solapi-Signature`, 원본 바이트) ② 시각(±300초) ③ 결속(URL 의 엔드포인트가 테넌트를
정하고, `messageId` 가 그 테넌트의 `Message.provider_id` 일 때만) ④ 중복((엔드포인트, messageId,
서명된 본문 항목)마다 조회 한 번 — Outbox 멱등 키). 서명 머리 모양이 틀리면 400.
"""

from __future__ import annotations

import hashlib
import hmac
import json

from django.http import HttpRequest, JsonResponse
from django.urls import URLPattern, path
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from sandcorp_kit.core import ids, outbox
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import current_tenant, with_tenant
from sandcorp_kit.core.errors import error_response
from sandcorp_kit.notify.delivery import STATUS_TOPIC, WEBHOOK_STEP
from sandcorp_kit.notify.models import Message, WebhookEndpoint
from sandcorp_kit.notify.solapi import parse_signature, webhook_signature, well_formed

SIGNATURE_WINDOW = 300
ACTION = "notify.webhook"


def register_endpoint(provider: str = "solapi") -> WebhookEndpoint:
    """지금 테넌트의 웹훅 주소 하나. 비밀은 키트가 무작위로 만든다(대행사 등록 때 넣는다)."""
    endpoint = WebhookEndpoint(
        tenant=current_tenant(), provider=provider, secret=ids.token_urlsafe(32)
    )
    endpoint.save(force_insert=True)
    return endpoint


def _security(reason: str, endpoint: WebhookEndpoint, **meta: str) -> None:
    try:
        from sandcorp_kit.audit.security import record_security
    except ImportError:  # 감사 모듈 없이도 웹훅은 돈다
        return
    record_security(
        ACTION, reason, meta={"endpoint": endpoint.pk, **meta}, tenant_id=endpoint.tenant_id
    )


def _reject(reason: str, endpoint: WebhookEndpoint) -> JsonResponse:
    _security(reason, endpoint)
    return error_response("invalid_signature", "웹훅 서명을 받지 않았다", 401)


@csrf_exempt
@require_POST
def solapi(request: HttpRequest, endpoint_id: str) -> JsonResponse:
    endpoint = (
        WebhookEndpoint.objects.filter(pk=endpoint_id, provider="solapi")
        .select_related("tenant")
        .first()
    )
    if endpoint is None:
        return error_response("not_found", "없는 웹훅 주소", 404)
    parsed = parse_signature(request.headers.get("X-Solapi-Signature", ""))
    if parsed is None:
        # 서명이 없거나, 옛 `X-Solapi-Secret` 만 왔다(위변조·재전송을 못 막는다).
        return _reject("signature_missing", endpoint)
    t, v1 = parsed
    if not well_formed(t, v1):
        _security("signature_malformed", endpoint)
        return error_response("invalid_args", "서명 머리 모양이 틀렸다", 400)
    if abs(now().timestamp() - int(t)) > SIGNATURE_WINDOW:
        return _reject("signature_expired", endpoint)
    if not hmac.compare_digest(webhook_signature(endpoint.secret, t, request.body), v1):
        return _reject("signature_invalid", endpoint)
    try:
        events = json.loads(request.body)
    except ValueError:
        events = None
    if not isinstance(events, list):
        return error_response("invalid_args", "본문은 이벤트 배열이다", 400)
    with with_tenant(endpoint.tenant):
        for item in events:
            message_id = str(item.get("messageId", "")) if isinstance(item, dict) else ""
            message = Message.objects.filter(provider_id=message_id).first() if message_id else None
            if message is None:
                _security("unknown_message", endpoint, message_id=message_id[:100])
                continue
            outbox.enqueue(
                STATUS_TOPIC,
                {"message_id": message.pk, "step": WEBHOOK_STEP},
                # 서명된 본문 항목만으로 — 서명 밖 머리(Event-Name)로 중복을 못 뚫게
                idempotency_key=f"webhook:{endpoint.pk}:{message_id}:{_digest(item)}",
            )
    return JsonResponse({"status": "ok"})


def _digest(item: object) -> str:
    canonical = json.dumps(item, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()[:32]


def webhook_urls() -> list[URLPattern]:
    return [path("solapi/<str:endpoint_id>/", solapi, name="kit-notify-webhook-solapi")]
