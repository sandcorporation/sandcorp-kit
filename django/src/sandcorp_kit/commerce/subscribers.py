"""결제 승인 사건(`payments.payment.paid`)을 받아 주문을 결제 완료로 옮기고 재고를 차감한다.

M9 `Payment` 는 읽기만 한다. 잠금 순서는 결제 → 주문이다. 주문 전이·재고 차감·변동 장부 기록은
한 세이브포인트 안에서 함께 되거나 함께 안 된다. 같은 사건이 다시 와도 한 번만 반영된다."""

from __future__ import annotations

from django.db import OperationalError, transaction
from django.db.models import F

from sandcorp_kit.commerce.models import Order, OrderLine, Sku, StockMovement
from sandcorp_kit.commerce.service import (
    COMMERCE,
    ORDER_KIND,
    ORDER_LATE_PAID,
    ORDER_OVERSOLD,
    ORDER_PAID,
    alert,
    record,
)
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import current_tenant
from sandcorp_kit.core.errors import NeedsHuman, NotPermitted, Transient
from sandcorp_kit.core.events import EventEnvelope, emit, subscriber
from sandcorp_kit.core.scoped import get_scoped, scoped_update
from sandcorp_kit.payments.models import Payment
from sandcorp_kit.payments.service import PAYMENT_PAID


class _Short(Exception):
    """재고가 모자라 차감하지 못한 SKU — 세이브포인트를 되돌리는 데만 쓴다."""

    def __init__(self, sku_id: str) -> None:
        super().__init__(sku_id)
        self.sku_id = sku_id


@subscriber(PAYMENT_PAID, group="commerce.order_paid")
def on_payment_paid(envelope: EventEnvelope) -> None:
    ref = envelope.payload.get("order_ref")
    if not isinstance(ref, str) or not ref.startswith(f"{ORDER_KIND}:"):
        return  # 키트 주문이 아닌 결제(다른 종류의 order_ref)는 이 모듈 일이 아니다
    payment_id = envelope.payload.get("payment")
    if not isinstance(payment_id, str) or not payment_id:
        raise NeedsHuman("결제 승인 사건에 결제 id 가 없다")
    try:
        _settle(envelope, ref, payment_id)
    except OperationalError as exc:  # 교착·잠금 시간 초과 — 사건이 다시 배달된다
        raise Transient("주문 잠금을 얻지 못했다") from exc


def _settle(envelope: EventEnvelope, ref: str, payment_id: str) -> None:
    tenant_id = str(current_tenant().pk)
    if envelope.tenant_id != tenant_id:
        raise NotPermitted("사건의 테넌트가 처리 문맥과 다르다")
    # 결제 → 주문 순으로 잠근다. 다른 테넌트 행도 보여야 어긋남을 가릴 수 있다
    payment = (
        Payment._base_manager.select_for_update()  # check_tenancy: allow — 테넌트 불일치 검증
        .filter(pk=payment_id)
        .first()
    )
    if payment is None:
        raise NeedsHuman(f"결제 {payment_id} 가 없다")
    if str(payment.tenant_id) != tenant_id:
        raise NotPermitted("결제의 테넌트가 사건과 다르다")
    if payment.order_ref != ref:
        raise NeedsHuman("사건의 주문과 결제의 주문이 다르다")
    order = (
        Order._base_manager.select_for_update()  # check_tenancy: allow — 테넌트 불일치 검증
        .filter(pk=ref.partition(":")[2])
        .first()
    )
    if order is None:
        raise NeedsHuman(f"주문 {ref} 가 없다")
    if str(order.tenant_id) != tenant_id:
        raise NotPermitted("주문의 테넌트가 사건과 다르다")
    if payment.amount != order.total or payment.currency != order.currency:
        raise NeedsHuman(
            f"결제 금액 {payment.amount} {payment.currency} 이(가) 주문 합계 "
            f"{order.total} {order.currency} 와 다르다"
        )

    try:
        with transaction.atomic():
            changed = COMMERCE.transition(Order.objects, order.pk, "pay", payment_id=payment.pk)
            if changed:
                _deduct(order, payment)
    except _Short as short:
        _oversold(order, payment, short.sku_id)
        return
    if not changed:
        _reconcile(order, payment)
        return
    record(
        "commerce.order.paid",
        order,
        {"status": ("pending_payment", "paid"), "payment_id": (None, payment.pk)},
    )
    _emit(ORDER_PAID, order, payment, "paid")


def _deduct(order: Order, payment: Payment) -> None:
    """SKU id 순으로 조건부 차감한다 — 한 줄이라도 모자라면 `_Short`."""
    for line in OrderLine.objects.filter(order=order).order_by("sku_id"):
        quantity = line.quantity
        changed = scoped_update(
            Sku.objects.filter(pk=line.sku_id, stock__gte=quantity),
            stock=F("stock") - quantity,
            stock_revision=F("stock_revision") + 1,
        )
        if not changed:
            raise _Short(line.sku_id)
        StockMovement(
            order=order,
            sku_id=line.sku_id,
            cause=StockMovement.Cause.SALE,
            delta=-quantity,
            dedupe_key=f"{payment.pk}:sale:{line.sku_id}",
            created_at=now(),
        ).save(force_insert=True)


def _oversold(order: Order, payment: Payment, sku_id: str) -> None:
    """결제는 됐는데 재고가 없다 — 차감 없이 환불 대기로 옮긴다(환불 실행은 뒤 티켓)."""
    changed = COMMERCE.transition(Order.objects, order.pk, "oversold", payment_id=payment.pk)
    if not changed:
        _reconcile(order, payment)
        return
    mine = get_scoped(Order, order.pk)
    record(
        "commerce.order.oversold",
        mine,
        {"status": ("pending_payment", "refund_required"), "payment_id": (None, payment.pk)},
        {"sku": sku_id},
    )
    alert("commerce.order.oversold", mine, payment=payment.pk, sku=sku_id)
    _emit(ORDER_OVERSOLD, mine, payment, "oversold")


def _reconcile(order: Order, payment: Payment) -> None:
    """결제 전이가 0행 — 주문을 다시 읽어 지금 상태에 맞게 처리한다."""
    now_order = get_scoped(Order, order.pk)
    if now_order.payment_id == payment.pk:
        return  # ⓐ 같은 결제가 이미 반영됐다
    if now_order.payment_id is not None:
        # ⓒ 다른 결제가 이미 묶였다 — 이 결제는 사람이 본다(주문은 그대로)
        alert(
            "commerce.order.payment_conflict",
            now_order,
            payment=payment.pk,
            bound=now_order.payment_id,
        )
        return
    # ⓑ 취소된 주문에 결제가 늦게 도착했다 — 재고는 건드리지 않고 환불 대기로
    if now_order.status == Order.Status.CANCELLED and COMMERCE.transition(
        Order.objects, order.pk, "late_pay", payment_id=payment.pk
    ):
        mine = get_scoped(Order, order.pk)
        record(
            "commerce.order.late_paid",
            mine,
            {"status": ("cancelled", "refund_required"), "payment_id": (None, payment.pk)},
        )
        alert("commerce.order.late_paid", mine, payment=payment.pk)
        _emit(ORDER_LATE_PAID, mine, payment, "late_paid")
        return
    raise NeedsHuman(f"주문 {order.pk} 이(가) {now_order.status} 라 결제 승인을 반영할 수 없다")


def _emit(name: str, order: Order, payment: Payment, past: str) -> None:
    emit(
        name,
        payload={
            "order": order.pk,
            "payment": payment.pk,
            "total": order.total,
            "currency": order.currency,
        },
        aggregate=order,
        event_id=f"{order.pk}:{past}",
    )
