"""데모 결제 — 예약 수강료 결제와 사람 승인 환불(spec/modules/payments.md 「데모」).

1. 주문 해석기 `booking:<예약 id>` — 금액은 **서버가 수업의 수강료에서** 다시 계산한다.
   신청(`requested`) 상태이고 수강료가 있는 예약만 결제할 수 있다.
2. 결제가 승인되면(`payments.payment.paid`, 구독자는 `booking.subscribers`) `confirm_paid` 가
   예약을 확정한다 — 사건은 한 번 이상 올 수 있어 여러 번 불러도 같은 결과다.
3. 환불은 MCP 도구 `refund_payment`(`approval="human"`)가 제안만 만들고, 다른 직원이 웹 세션에서
   승인하면 `payments.refund` 동작이 `request_refund` 를 부른다(멱등 키 = 제안 id).
"""

from __future__ import annotations

from django.db import transaction

from booking import services
from booking.models import READ_BOOKING, Booking
from sandcorp_kit.ai.actions import ActionContext, Payload, action
from sandcorp_kit.ai.providers import JSON
from sandcorp_kit.core.errors import Conflict, InvalidArgs, NotFound
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.core.scoped import get_scoped
from sandcorp_kit.payments import service
from sandcorp_kit.payments.models import Payment
from sandcorp_kit.payments.orders import Order, order_resolver
from sandcorp_kit.payments.service import SCOPE_REFUND
from sandcorp_kit.perm.check import require

KIND = "booking"
REFUND_PAYMENT = "payments.refund"


def booking_ref(booking_id: int) -> str:
    return f"{KIND}:{booking_id}"


@order_resolver(KIND)
def booking_order(principal: Principal, ident: str) -> Order:
    """결제할 예약 → 주문. 금액·이름은 수업에서 읽는다(클라이언트가 보낸 금액은 없다)."""
    require(principal, READ_BOOKING)
    try:
        booking = get_scoped(Booking, int(ident))
    except (ValueError, Booking.DoesNotExist) as error:
        raise NotFound("주문이 없다") from error
    if booking.status != Booking.Status.REQUESTED:
        raise Conflict("결제할 수 없는 예약 상태", extra={"status": booking.status})
    fee = booking.course.fee
    if fee <= 0:
        raise Conflict("수강료가 없는 수업이다")
    return Order(fee, f"{booking.course.name} 수강료")


def confirm_paid(order_ref: str) -> bool:
    """결제가 끝난 예약을 확정한다. 이미 확정이면 건드리지 않는다(돌려주는 값 = 이번에 확정했나).

    승인 뒤에 신청이 만료됐어도 돈이 들어왔으니 확정한다. 취소된 예약은 그대로 둔다 — 환불은
    사람이 판단한다."""
    kind, _, ident = order_ref.partition(":")
    if kind != KIND or not ident.isdigit():
        return False
    with transaction.atomic():
        booking = Booking.objects.select_for_update().filter(pk=int(ident)).first()
        if booking is None or booking.status not in (
            Booking.Status.REQUESTED,
            Booking.Status.EXPIRED,
        ):
            return False
        booking.status = Booking.Status.CONFIRMED
        booking.save(update_fields=["status"])
        services.notify_confirmed(booking)
        services.sync_reminder(booking)
    return True


def _payment(payload: Payload) -> Payment:
    ident = payload.get("payment")
    row = Payment.objects.filter(pk=ident).first() if isinstance(ident, str) else None
    if row is None:
        raise NotFound("결제가 없다")
    return row


def _amount(payload: Payload) -> int:
    amount = payload.get("amount")
    if not isinstance(amount, int) or isinstance(amount, bool) or amount <= 0:
        raise InvalidArgs("환불 금액이 필요하다", fields={"amount": ["required"]})
    return amount


def _preview(payload: Payload) -> JSON:
    payment = _payment(payload)
    return {
        "order_ref": payment.order_ref,
        "paid": payment.amount,
        "refund": _amount(payload),
        "reason": payload.get("reason"),
    }


@action(
    REFUND_PAYMENT,
    scope=SCOPE_REFUND,
    target=_payment,
    preview=_preview,
    approval="human",
)
def refund(ctx: ActionContext, payload: Payload) -> JSON:
    """결제를 환불한다(전액 또는 부분)."""
    payment = _payment(payload)
    reason = payload.get("reason")
    done = service.request_refund(
        ctx.principal,
        payment.pk,
        amount=_amount(payload),
        reason=reason if isinstance(reason, str) else "",
        idempotency_key=ctx.execution_key,
    )
    return {"refund": done.pk, "status": done.status}
