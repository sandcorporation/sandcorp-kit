"""결제 승인 사건(`payments.payment.paid`)을 받아 주문을 결제 완료로 옮기고 재고를 차감한다.
환불 완료 사건(`payments.refund.completed`)은 결속 결제가 전액 환불되면 주문을 닫는다.

M9 `Payment` 는 읽기만 한다. 잠금 순서는 결제 → 주문이다. 주문 전이·재고 차감·변동 장부 기록은
한 세이브포인트 안에서 함께 되거나 함께 안 된다. 같은 사건이 다시 와도 한 번만 반영된다."""

from __future__ import annotations

import logging

from django.apps import apps
from django.db import OperationalError, transaction

from sandcorp_kit.commerce import stock
from sandcorp_kit.commerce.models import Order
from sandcorp_kit.commerce.refunds import order_of
from sandcorp_kit.commerce.service import (
    COMMERCE,
    ORDER_KIND,
    ORDER_LATE_PAID,
    ORDER_OVERSOLD,
    ORDER_PAID,
    ORDER_REFUNDED,
    alert,
    record,
)
from sandcorp_kit.core.context import current_tenant
from sandcorp_kit.core.errors import NeedsHuman, NotPermitted, Transient
from sandcorp_kit.core.events import EventEnvelope, emit, subscriber
from sandcorp_kit.core.scoped import get_scoped
from sandcorp_kit.payments.models import Payment, Refund
from sandcorp_kit.payments.service import PAYMENT_PAID, REFUND_COMPLETED

ops_log = logging.getLogger("sandcorp_kit.ops")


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
                stock.deduct(order.pk, payment.pk)
    except stock.OutOfStock as short:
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
    """결제 전이가 0행 — 지금 상태에 맞게 처리한다.

    `order` 는 `_settle` 이 결제 → 주문 순으로 잠그고 읽은 행이다. MySQL REPEATABLE READ 에서 일반
    SELECT 로 다시 읽으면 바깥 트랜잭션의 첫 스냅샷(취소 전 `pending_payment`)이 보이므로, 다시
    읽지 않고 잠금 읽기로 얻은 이 행을 쓴다(잠금을 쥔 동안 바뀌지 않는다)."""
    now_order = order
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


@subscriber(REFUND_COMPLETED, group="commerce.order_refunded")
def on_refund_completed(envelope: EventEnvelope) -> None:
    payment_id = envelope.payload.get("payment")
    if not isinstance(payment_id, str) or not payment_id:
        raise NeedsHuman("환불 완료 사건에 결제 id 가 없다")
    try:
        _close(envelope, payment_id)
    except OperationalError as exc:  # 교착·잠금 시간 초과 — 사건이 다시 배달된다
        raise Transient("주문 잠금을 얻지 못했다") from exc


def _close(envelope: EventEnvelope, payment_id: str) -> None:
    tenant_id = str(current_tenant().pk)
    payment = (
        Payment._base_manager.select_for_update()  # check_tenancy: allow — 테넌트 불일치 검증
        .filter(pk=payment_id)
        .first()
    )
    if payment is None:
        raise NeedsHuman(f"결제 {payment_id} 가 없다")
    if not payment.order_ref.startswith(f"{ORDER_KIND}:"):
        return  # 키트 주문이 아닌 결제
    if envelope.tenant_id != tenant_id or str(payment.tenant_id) != tenant_id:
        _skip("tenant_mismatch", payment)
        return
    order = order_of(payment)
    if order is None:
        raise NeedsHuman(f"주문 {payment.order_ref} 가 없다")
    if str(order.tenant_id) != tenant_id:
        _skip("tenant_mismatch", payment)
        return
    if order.payment_id is None:
        _skip("order_unbound", payment, order)
        return
    if order.payment_id != payment.pk:
        _skip("extra_payment", payment, order)  # 추가 결제의 환불 — 주문은 그대로
        return
    if order.status == Order.Status.REFUNDED:
        return  # 재전달
    if order.status not in (Order.Status.PAID, Order.Status.REFUND_REQUIRED):
        raise NeedsHuman(f"주문 {order.pk} 이(가) {order.status} 인데 환불이 끝났다")
    # 잠금 읽기 — MySQL REPEATABLE READ 의 일반 집계는 바깥 트랜잭션의 첫 스냅샷이라, 그 뒤에
    # 완료된 환불을 놓쳐 전액 환불된 주문을 닫지 못한다. 결제 → 주문 잠금 뒤의 잠금 읽기다
    done = sum(
        Refund.objects.select_for_update()
        .filter(payment=payment, status=Refund.Status.COMPLETED)
        .values_list("amount", flat=True)
    )
    if done != payment.amount:
        raise NeedsHuman(f"결제 {payment.pk} 의 완료 환불 합계 {done} 이(가) 결제 금액과 다르다")
    before = order.status
    if not COMMERCE.transition(Order.objects, order.pk, "refund"):
        raise NeedsHuman(f"주문 {order.pk} 을(를) 환불됨으로 옮기지 못했다")
    mine = get_scoped(Order, order.pk)
    record(
        "commerce.order.refunded",
        mine,
        {"status": (before, "refunded")},
        {"payment_id": payment.pk},
    )
    emit(
        ORDER_REFUNDED,
        payload={
            "order": mine.pk,
            "payment": payment.pk,
            "total": mine.total,
            "currency": mine.currency,
        },
        aggregate=mine,
        event_id=f"{mine.pk}:refunded",
    )


def _skip(reason: str, payment: Payment, order: Order | None = None) -> None:
    """주문을 바꾸지 않고 끝낸다 — 운영 로그와 감사만 남기고 올리지 않는다."""
    ops_log.warning(
        "commerce 환불 완료를 주문에 반영하지 않았다 reason=%s payment=%s order_ref=%s",
        reason,
        payment.pk,
        payment.order_ref,
    )
    if not apps.is_installed("sandcorp_kit.audit"):
        return
    try:
        with transaction.atomic():
            from sandcorp_kit.audit.record import record_change

            record_change(
                "commerce.order.refund_skipped",
                target_type="payment",
                target_id=payment.pk,
                changes={},
                meta={
                    "reason": reason,
                    "order_ref": payment.order_ref,
                    "order_status": None if order is None else order.status,
                },
            )
    except Exception:
        ops_log.exception("commerce 환불 건너뜀 감사 기록 실패 payment=%s", payment.pk)
