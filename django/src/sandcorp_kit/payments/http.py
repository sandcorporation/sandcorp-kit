"""결제 HTTP — `path("kit/payments/", include(payments_urls(<요청 → 주체>)))`.

| 길 | 뜻 |
|---|---|
| `POST prepare` | 시작 `{order_ref, gateway}` → 201 `{payment, checkout}`(금액은 서버가 정함) |
| `POST payments/<id>/complete` | 결제창 결과 `{paymentKey, orderId, amount}` 로 승인 → 결제 |
| `POST payments/<id>/confirm` | 결제 토큰 `{payment_token}` 승인(수동 승인 PG 만, 아니면 501) |
| `GET payments/<id>` | 결제 하나 |

| `GET settlements` | 정산 기간 목록(`payments.settle_read`) |
| `GET settlements/<id>` | 기간 하나와 줄(정규 + 조정) |
| `POST settlements/<id>/close` | 기간 닫기(`payments.settle`, 끝난 것만) |
| `POST settlements/<id>/adjustments` | 조정 줄 더하기 `{target, gross, refunded, fee, note}`(201) |

환불은 이 길에 없다 — 사람 승인(M3 `approval="human"`)을 거치는 앱 쪽 입구가
`service.request_refund` 를 부른다. 웹훅은 `payments.webhooks`.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping

from django.http import HttpRequest, JsonResponse
from django.urls import URLPattern, path
from django.views.decorators.http import require_GET, require_POST

from sandcorp_kit.core.errors import InvalidArgs
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.payments import service, settlement
from sandcorp_kit.payments.gateway import CheckoutParams
from sandcorp_kit.payments.models import Payment, SettlementLine, SettlementPeriod
from sandcorp_kit.perm.check import require

PrincipalOf = Callable[[HttpRequest], Principal]
_DUMPS = {"ensure_ascii": False}


def payment_json(payment: Payment) -> dict[str, object]:
    """공개 모양 — PG 거래 id·원본 응답·불일치 사유는 내보내지 않는다."""
    return {
        "id": payment.pk,
        "order_ref": payment.order_ref,
        "amount": payment.amount,
        "currency": payment.currency,
        "status": payment.status,
        "gateway": payment.gateway,
        "method": payment.method,
        "paid_at": None if payment.paid_at is None else payment.paid_at.isoformat(),
        "receipt_url": payment.receipt_url,
        "cancelled_amount": payment.cancelled_amount,
        "needs_review": bool(payment.mismatch),
        "created_at": payment.created_at.isoformat(),
    }


def period_json(period: SettlementPeriod) -> dict[str, object]:
    return {
        "id": period.pk,
        "key": period.key,
        "starts_at": period.starts_at.isoformat(),
        "ends_at": period.ends_at.isoformat(),
        "status": period.status,
        "closed_at": None if period.closed_at is None else period.closed_at.isoformat(),
    }


def line_json(line: SettlementLine) -> dict[str, object]:
    return {
        "id": line.pk,
        "kind": line.kind,
        "seq": line.seq,
        "target": line.target,
        "payment_count": line.payment_count,
        "gross": line.gross,
        "refunded": line.refunded,
        "fee": line.fee,
        "payout": line.payout,
        "note": line.note,
    }


def checkout_json(params: CheckoutParams) -> dict[str, object]:
    return {
        "payment_id": params.payment_id,
        "amount": params.amount,
        "currency": params.currency,
        "name": params.name,
        "store_id": params.store_id,
        "client_key": params.client_key,
    }


def _body(request: HttpRequest) -> dict[str, object]:
    try:
        value = json.loads(request.body or b"{}")
    except ValueError:
        raise InvalidArgs("JSON 본문이 필요하다") from None
    if not isinstance(value, dict):
        raise InvalidArgs("JSON 객체가 필요하다")
    return value


def _text(body: Mapping[str, object], name: str) -> str:
    value = body.get(name)
    if not isinstance(value, str) or not value:
        raise InvalidArgs(f"{name} 이 필요하다", fields={name: ["required"]})
    return value


def _integer(body: Mapping[str, object], name: str) -> int:
    """정수 칸 — 없으면 0, 문자열·소수·불리언은 거부."""
    value = body.get(name, 0)
    if isinstance(value, bool) or not isinstance(value, int):
        raise InvalidArgs(f"{name} 은 정수", fields={name: ["invalid"]})
    return value


def _strings(body: Mapping[str, object]) -> dict[str, str]:
    """결제창 결과 — 값은 문자열로만 받는다(숫자는 문자열로 바꿔 서버 값과 비교한다)."""
    found: dict[str, str] = {}
    for name, value in body.items():
        if isinstance(value, bool) or not isinstance(value, str | int):
            raise InvalidArgs(f"{name} 은 문자열", fields={name: ["invalid"]})
        found[name] = str(value)
    return found


def payments_urls(principal_of: PrincipalOf) -> list[URLPattern]:
    @require_POST
    def prepare(request: HttpRequest) -> JsonResponse:
        who = principal_of(request)  # 본문보다 먼저 — 로그인 안 한 요청은 본문과 무관하게 401
        body = _body(request)
        checkout = service.prepare(who, _text(body, "order_ref"), gateway=_text(body, "gateway"))
        return JsonResponse(
            {"payment": payment_json(checkout.payment), "checkout": checkout_json(checkout.params)},
            status=201,
            json_dumps_params=_DUMPS,
        )

    @require_POST
    def complete(request: HttpRequest, payment_id: str) -> JsonResponse:
        who = principal_of(request)
        payment = service.complete(who, payment_id, _strings(_body(request)))
        return JsonResponse(payment_json(payment), json_dumps_params=_DUMPS)

    @require_POST
    def confirm(request: HttpRequest, payment_id: str) -> JsonResponse:
        who = principal_of(request)
        token = _text(_body(request), "payment_token")
        payment = service.confirm_manual(who, payment_id, token)
        return JsonResponse(payment_json(payment), json_dumps_params=_DUMPS)

    @require_GET
    def detail(request: HttpRequest, payment_id: str) -> JsonResponse:
        payment = service.get_payment(principal_of(request), payment_id)
        return JsonResponse(payment_json(payment), json_dumps_params=_DUMPS)

    @require_GET
    def settlements(request: HttpRequest) -> JsonResponse:
        found = settlement.list_periods(principal_of(request))
        return JsonResponse({"periods": [period_json(p) for p in found]}, json_dumps_params=_DUMPS)

    @require_GET
    def settlement_detail(request: HttpRequest, period_id: str) -> JsonResponse:
        period, lines = settlement.lines_of(principal_of(request), period_id)
        body = {**period_json(period), "lines": [line_json(line) for line in lines]}
        return JsonResponse(body, json_dumps_params=_DUMPS)

    @require_POST
    def settlement_close(request: HttpRequest, period_id: str) -> JsonResponse:
        period = settlement.close(principal_of(request), period_id)
        return JsonResponse(period_json(period), json_dumps_params=_DUMPS)

    @require_POST
    def settlement_adjust(request: HttpRequest, period_id: str) -> JsonResponse:
        who = principal_of(request)
        require(
            who, settlement.SCOPE_SETTLEMENT
        )  # 본문보다 먼저 — 스코프 없는 요청은 본문과 무관하게 403
        body = _body(request)
        line = settlement.adjust(
            who,
            period_id,
            target=_text(body, "target"),
            gross=_integer(body, "gross"),
            refunded=_integer(body, "refunded"),
            fee=_integer(body, "fee"),
            note=_text(body, "note"),
        )
        return JsonResponse(line_json(line), status=201, json_dumps_params=_DUMPS)

    return [
        path("settlements", settlements, name="kit-payments-settlements"),
        path(
            "settlements/<str:period_id>/close", settlement_close, name="kit-payments-settle-close"
        ),
        path(
            "settlements/<str:period_id>/adjustments",
            settlement_adjust,
            name="kit-payments-settle-adjust",
        ),
        path("settlements/<str:period_id>", settlement_detail, name="kit-payments-settlement"),
        path("prepare", prepare, name="kit-payments-prepare"),
        path("payments/<str:payment_id>/complete", complete, name="kit-payments-complete"),
        path("payments/<str:payment_id>/confirm", confirm, name="kit-payments-confirm"),
        path("payments/<str:payment_id>", detail, name="kit-payments-detail"),
    ]
