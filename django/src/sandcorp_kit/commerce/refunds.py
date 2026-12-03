"""M9 환불 정책 훅 — 키트 주문의 결제에 환불을 걸기 전에 막을 것은 막는다.

키트는 환불을 스스로 시작하지 않는다(운영자가 M9 환불 도구로 한다). 훅은 검사만 하고 쓰지 않는다.
`request_refund` 가 결제 행을 잠근 뒤 부르므로 잠금 순서는 결제 → 주문이다(이행은 주문 → 환불 행을
읽으므로 고리가 없다). 환불이 끝난 뒤 주문을 닫는 쪽은 `subscribers.py` 다."""

from __future__ import annotations

from sandcorp_kit.commerce.models import Order
from sandcorp_kit.commerce.service import COMMERCE, ORDER_KIND
from sandcorp_kit.core.errors import NotPermitted, Rejected
from sandcorp_kit.payments.errors import RefundNotAllowed
from sandcorp_kit.payments.models import Payment
from sandcorp_kit.payments.policy import refund_policy

_PREFIX = f"{ORDER_KIND}:"


def order_of(payment: Payment) -> Order | None:
    """결제의 주문 행을 잠그고 읽는다 — 결제 잠금을 쥔 채 부른다(결제 → 주문)."""
    return (
        Order._base_manager.select_for_update()  # check_tenancy: allow — 테넌트 불일치 검증
        .filter(pk=payment.order_ref.partition(":")[2])
        .first()
    )


@refund_policy("commerce")
def check_order_refund(payment: Payment, amount: int) -> None:
    """키트 주문(`ord:`)의 결제에 환불을 걸 수 있는가 — 검사만 한다(주문 전이·쓰기 없음)."""
    if not payment.order_ref.startswith(_PREFIX):
        return
    if amount != payment.amount:
        raise Rejected.at("amount", "full_refund_only", "주문 결제는 전액만 환불할 수 있다")
    order = order_of(payment)
    if order is None:
        raise RefundNotAllowed("주문이 없다", extra={"reason": "order_missing"})
    if order.tenant_id != payment.tenant_id:
        raise NotPermitted("결제와 주문의 테넌트가 다르다")
    if order.payment_id is None:
        # 환불 사건이 결제 사건을 앞지르지 못한다 — 결속 전에는 환불을 시작하지 않는다
        raise RefundNotAllowed("주문에 결제가 묶이기 전이다", extra={"reason": "order_unbound"})
    if order.payment_id == payment.pk:
        COMMERCE.check(order.status, "refund")  # fulfilled·refunded → IllegalTransition
    # 결속된 것과 다른 결제(추가 결제)는 전액이면 허용하고 주문은 건드리지 않는다
