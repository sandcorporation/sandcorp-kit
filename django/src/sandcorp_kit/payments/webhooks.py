"""결제 웹훅 `POST /kit/payments/webhooks/<gateway>/<token>/`(payments.md 「웹훅」).

웹훅 본문은 「다시 조회하라」는 신호일 뿐이다 — 상태·금액은 PG 재조회(`fetch`)로만 정한다.
인증은 ① 주소 토큰(`<엔드포인트 id>.<비밀>`, 해시 비교 — 틀리면 404) ② 어댑터의 서명 확인
(`verify_webhook`, 틀리면 401 과 보안 기록). 결속은 주소가 정한 (테넌트, 어댑터, 계정 ID) 안의
결제 id 만. 안정 이벤트 id 가 있으면 같은 id 는 재조회 없이 버리고, 없으면 매번 재조회하되 저장은
멱등이다. 재조회 실패는 503 — PG 가 다시 보낸다. 결속 불일치는 200(PG 재전송으로 풀리지 않는다)과
표시·운영 알림.
"""

from __future__ import annotations

from django.core.exceptions import ImproperlyConfigured
from django.http import HttpRequest, JsonResponse
from django.urls import URLPattern, path
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from sandcorp_kit.core.conf import tenancy
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import InvalidArgs, NotFound, Transient
from sandcorp_kit.payments import service, slots
from sandcorp_kit.payments.errors import PaymentMismatch, Uncertain, WebhookRejected
from sandcorp_kit.payments.gateway import WebhookRequest
from sandcorp_kit.payments.models import WebhookEndpoint

ACTION = "payments.webhook"
MAX_BODY = 64 * 1024


def _security(reason: str, endpoint: WebhookEndpoint, **meta: str) -> None:
    try:
        from sandcorp_kit.audit.security import record_security
    except ImportError:  # 감사 모듈 없이도 웹훅은 돈다
        return
    record_security(
        ACTION, reason, meta={"endpoint": endpoint.pk, **meta}, tenant_id=endpoint.tenant_id
    )


@csrf_exempt
@require_POST
def receive(request: HttpRequest, gateway: str, token: str) -> JsonResponse:
    endpoint = service.find_endpoint(gateway, token)
    if endpoint is None:
        raise NotFound("없는 웹훅 주소")
    if len(request.body) > MAX_BODY:
        raise InvalidArgs("본문이 너무 크다")
    with with_tenant(endpoint.tenant):
        try:
            adapter = slots.gateway.resolve_recorded(
                gateway,
                tenant=endpoint.tenant if tenancy() == "multi" else None,
                adapter=endpoint.adapter,
                account_id=endpoint.account_id,
            )
        except ImproperlyConfigured as error:
            _security("account_missing", endpoint)
            raise Transient("웹훅 계정을 지금 쓸 수 없다") from error
        headers = {name.lower(): value for name, value in request.headers.items()}
        try:
            event = adapter.verify_webhook(WebhookRequest(headers, request.body))
        except WebhookRejected as rejected:
            _security(rejected.reason, endpoint)
            raise
        if not event.payment_id:
            return JsonResponse({"status": "ignored"})
        try:
            outcome = service.receive_webhook(endpoint, event.payment_id, event.event_id)
        except PaymentMismatch:
            return JsonResponse({"status": "mismatch"})
        except Uncertain as error:
            raise Transient("결제 조회를 지금 못 했다 — 다시 보낸다") from error
        if outcome.status == "unknown_payment":
            _security("unknown_payment", endpoint)
    return JsonResponse({"status": outcome.status})


def webhook_urls() -> list[URLPattern]:
    return [path("<str:gateway>/<str:token>/", receive, name="kit-payments-webhook")]
