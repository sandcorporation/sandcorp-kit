"""결제 HTTP(spec/openapi/payments.yaml, `ninja` extra).

`api.add_router("kit/payments/", router(<요청 → 주체>))`.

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
`service.request_refund` 를 부른다.

웹훅은 따로 붙인다: `api.add_router("kit/payments/webhooks/", webhook_router())`.
"""

from __future__ import annotations

from typing import Annotated, Any

from django.http import HttpRequest
from ninja import Router
from ninja.responses import Status
from pydantic import (
    AfterValidator,
    ConfigDict,
    Field,
    ValidationInfo,
    WithJsonSchema,
    field_validator,
)

from sandcorp_kit.core.api import (
    TENANT_HEADER,
    JsonBody,
    KitCoreError,
    KitIn,
    KitOut,
    PrincipalOf,
    errors,
    field_error,
    headers,
    kit_router,
    object_body,
    seal,
)
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.payments import service, settlement, webhooks
from sandcorp_kit.payments.gateway import CheckoutParams
from sandcorp_kit.payments.models import Payment, SettlementLine, SettlementPeriod
from sandcorp_kit.perm.check import require


def _required_text(value: object, info: ValidationInfo) -> str:
    if not isinstance(value, str) or not value:
        raise field_error("required", f"{info.field_name} 이 필요하다")
    return value


def _integer(value: object, info: ValidationInfo) -> int:
    """정수 칸 — 문자열·소수·불리언·null 은 거부(없으면 기본값 0)."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise field_error("invalid", f"{info.field_name} 은 정수")
    return value


def _strings(body: dict[str, Any]) -> dict[str, str]:
    """결제창 결과 — 값은 문자열로만 받는다(숫자는 문자열로 바꿔 서버 값과 비교한다)."""
    found: dict[str, str] = {}
    for name, value in body.items():
        if isinstance(value, bool) or not isinstance(value, str | int):
            raise field_error("invalid", f"{name} 은 문자열", at=name)
        found[name] = str(value)
    return found


_Text = Annotated[Any, WithJsonSchema({"type": "string"})]
_Integer = Annotated[Any, WithJsonSchema({"type": "integer"})]
# 키가 PG 마다 달라 Schema 클래스를 두지 않는다 — 모르는 키도 그대로 어댑터에 간다.
_Result = Annotated[
    dict[str, Any],
    WithJsonSchema({"type": "object", "additionalProperties": {"type": ["string", "integer"]}}),
    AfterValidator(_strings),
]


class KitPaymentsPrepareIn(KitIn):
    model_config = ConfigDict(json_schema_extra={"required": ["order_ref", "gateway"]})

    order_ref: _Text = Field(default=None, validate_default=True)
    gateway: _Text = Field(default=None, validate_default=True)

    _text = field_validator("order_ref", "gateway")(_required_text)


class KitPaymentsConfirmIn(KitIn):
    model_config = ConfigDict(json_schema_extra={"required": ["payment_token"]})

    payment_token: _Text = Field(default=None, validate_default=True)

    _text = field_validator("payment_token")(_required_text)


class KitPaymentsAdjustmentIn(KitIn):
    model_config = ConfigDict(json_schema_extra={"required": ["target", "note"]})

    # 칸 순서가 첫 오류 문장을 정한다.
    target: _Text = Field(default=None, validate_default=True)
    gross: _Integer = 0
    refunded: _Integer = 0
    fee: _Integer = 0
    note: _Text = Field(default=None, validate_default=True)

    _text = field_validator("target", "note")(_required_text)
    _amount = field_validator("gross", "refunded", "fee")(_integer)


_DateTime = Annotated[str, Field(json_schema_extra={"format": "date-time"})]
_NullTime = Annotated[
    str | None, WithJsonSchema({"type": ["string", "null"], "format": "date-time"})
]
_PaymentStatus = Annotated[
    str, WithJsonSchema({"type": "string", "enum": list(Payment.Status.values)})
]
_PeriodStatus = Annotated[
    str, WithJsonSchema({"type": "string", "enum": list(SettlementPeriod.Status.values)})
]
_LineKind = Annotated[
    str, WithJsonSchema({"type": "string", "enum": list(SettlementLine.Kind.values)})
]


class KitPaymentsPayment(KitOut):
    id: str
    order_ref: str
    amount: int
    currency: str
    status: _PaymentStatus
    gateway: str
    method: str
    paid_at: _NullTime
    receipt_url: str
    cancelled_amount: int
    needs_review: bool
    created_at: _DateTime


class KitPaymentsCheckout(KitOut):
    payment_id: str
    amount: int
    currency: str
    name: str
    store_id: str
    client_key: str


class KitPaymentsPrepared(KitOut):
    payment: KitPaymentsPayment
    checkout: KitPaymentsCheckout


class KitPaymentsPeriod(KitOut):
    id: str
    key: str
    starts_at: _DateTime
    ends_at: _DateTime
    status: _PeriodStatus
    closed_at: _NullTime


class KitPaymentsPeriods(KitOut):
    periods: list[KitPaymentsPeriod]


class KitPaymentsLine(KitOut):
    id: str
    kind: _LineKind
    seq: int
    target: str
    payment_count: int
    gross: int
    refunded: int
    fee: int
    payout: int
    note: str


class KitPaymentsPeriodDetail(KitPaymentsPeriod):
    lines: list[KitPaymentsLine]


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


def router(principal_of: PrincipalOf) -> Router:
    routes = kit_router("kit-payments")
    tenant = headers(TENANT_HEADER)

    def who(request: HttpRequest) -> Principal:
        return request.auth  # type: ignore[attr-defined, no-any-return]  # `auth` 결과

    def settler(request: HttpRequest) -> Principal:
        """본문보다 먼저 — 스코프 없는 요청은 본문과 무관하게 403."""
        principal = principal_of(request)
        require(principal, settlement.SCOPE_SETTLEMENT)
        return principal

    @routes.post(
        "prepare",
        auth=principal_of,
        throttle=[],
        response={201: KitPaymentsPrepared, **errors(400, 401, 403, 404, 409)},
        operation_id="preparePayment",
        url_name="kit-payments-prepare",
        summary="결제 시작 — 금액은 서버가 정한다",
        openapi_extra=tenant,
    )
    def prepare(
        request: HttpRequest, payload: JsonBody[KitPaymentsPrepareIn] = object_body()
    ) -> Status[dict[str, object]]:
        checkout = service.prepare(who(request), payload.order_ref, gateway=payload.gateway)
        return Status(
            201,
            {"payment": payment_json(checkout.payment), "checkout": checkout_json(checkout.params)},
        )

    @routes.post(
        "payments/{payment_id}/complete",
        auth=principal_of,
        throttle=[],
        response={200: KitPaymentsPayment, **errors(400, 401, 403, 404, 409, 500)},
        operation_id="completePayment",
        url_name="kit-payments-complete",
        summary="결제창 결과로 승인",
        openapi_extra=tenant,
    )
    def complete(
        request: HttpRequest, payment_id: str, payload: JsonBody[_Result] = object_body()
    ) -> dict[str, object]:
        return payment_json(service.complete(who(request), payment_id, payload))

    @routes.post(
        "payments/{payment_id}/confirm",
        auth=principal_of,
        throttle=[],
        response={
            200: KitPaymentsPayment,
            **errors(400, 401, 403, 404, 409),
            501: KitCoreError,
        },
        operation_id="confirmPayment",
        url_name="kit-payments-confirm",
        summary="결제 토큰 승인(수동 승인 PG 만)",
        openapi_extra=tenant,
    )
    def confirm(
        request: HttpRequest,
        payment_id: str,
        payload: JsonBody[KitPaymentsConfirmIn] = object_body(),
    ) -> dict[str, object]:
        return payment_json(service.confirm_manual(who(request), payment_id, payload.payment_token))

    @routes.get(
        "payments/{payment_id}",
        auth=principal_of,
        throttle=[],
        response={200: KitPaymentsPayment, **errors(401, 403, 404)},
        operation_id="getPayment",
        url_name="kit-payments-detail",
        summary="결제 하나",
        openapi_extra=tenant,
    )
    def detail(request: HttpRequest, payment_id: str) -> dict[str, object]:
        return payment_json(service.get_payment(who(request), payment_id))

    @routes.get(
        "settlements",
        auth=principal_of,
        throttle=[],
        response={200: KitPaymentsPeriods, **errors(401, 403)},
        operation_id="listSettlements",
        url_name="kit-payments-settlements",
        summary="정산 기간 목록",
        openapi_extra=tenant,
    )
    def settlements(request: HttpRequest) -> dict[str, object]:
        return {"periods": [period_json(p) for p in settlement.list_periods(who(request))]}

    @routes.get(
        "settlements/{period_id}",
        auth=principal_of,
        throttle=[],
        response={200: KitPaymentsPeriodDetail, **errors(401, 403, 404)},
        operation_id="getSettlement",
        url_name="kit-payments-settlement",
        summary="정산 기간 하나와 줄",
        openapi_extra=tenant,
    )
    def settlement_detail(request: HttpRequest, period_id: str) -> dict[str, object]:
        period, lines = settlement.lines_of(who(request), period_id)
        return {**period_json(period), "lines": [line_json(line) for line in lines]}

    @routes.post(
        "settlements/{period_id}/close",
        auth=principal_of,
        throttle=[],
        response={200: KitPaymentsPeriod, **errors(401, 403, 404, 409)},
        operation_id="closeSettlement",
        url_name="kit-payments-settle-close",
        summary="정산 기간 닫기",
        openapi_extra=tenant,
    )
    def settlement_close(request: HttpRequest, period_id: str) -> dict[str, object]:
        return period_json(settlement.close(who(request), period_id))

    @routes.post(
        "settlements/{period_id}/adjustments",
        auth=settler,
        throttle=[],
        response={201: KitPaymentsLine, **errors(400, 401, 403, 404, 409)},
        operation_id="adjustSettlement",
        url_name="kit-payments-settle-adjust",
        summary="조정 줄 더하기",
        openapi_extra=tenant,
    )
    def settlement_adjust(
        request: HttpRequest,
        period_id: str,
        payload: JsonBody[KitPaymentsAdjustmentIn] = object_body(),
    ) -> Status[dict[str, object]]:
        line = settlement.adjust(
            who(request),
            period_id,
            target=payload.target,
            gross=payload.gross,
            refunded=payload.refunded,
            fee=payload.fee,
            note=payload.note,
        )
        return Status(201, line_json(line))

    return seal(routes)


WEBHOOK_PATH = "{str:gateway}/{str:token}/"


class KitPaymentWebhookResult(KitOut):
    status: str


def webhook_router() -> Router:
    """PG 웹훅(CSRF 면제 — 주소 토큰과 어댑터 서명이 인증이다). 본문은 바이트 그대로 넘긴다."""
    routes = kit_router("kit-payments")

    @routes.post(
        WEBHOOK_PATH,
        auth=None,
        throttle=[],
        response={200: KitPaymentWebhookResult, **errors(400, 401, 404, 503)},
        operation_id="receivePaymentWebhook",
        url_name="kit-payments-webhook",
        summary="결제 대행사 웹훅",
        openapi_extra={
            "requestBody": {"required": True, "content": {"application/json": {}}},
        },
    )
    def receive_webhook(request: HttpRequest, gateway: str, token: str) -> dict[str, str]:
        status = webhooks.receive(gateway, token, request.headers, lambda: request.body)
        return {"status": status}

    return seal(routes, exempt=(WEBHOOK_PATH,))
