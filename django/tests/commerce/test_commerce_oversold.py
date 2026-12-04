"""초과 판매·늦은 결제·추가 결제 — 결제 승인 구독자가 환불 대기로 옮기고 알리되, 환불은 시작하지
않는다(규약: spec/modules/commerce.md 「초과 판매」)."""

from __future__ import annotations

import logging
from typing import Any

import pytest

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.commerce.models import Order, Sku, StockMovement
from sandcorp_kit.commerce.subscribers import on_payment_paid
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.events import EventEnvelope, emit
from sandcorp_kit.core.models import ProcessedEvent
from sandcorp_kit.payments import fake
from sandcorp_kit.payments.models import Payment, Refund
from sandcorp_kit.payments.service import PAYMENT_PAID
from tests.commerce_helpers import Store, build_store, enter_store
from tests.shared_rows import shared_fixture

pytestmark = pytest.mark.django_db

PG = fake.PG
GROUP = "commerce.order_paid"


store = shared_fixture(build_store, enter_store, name="store")


def handle_paid(store: Store, row: Payment) -> None:
    """`payments.payment.paid` 를 구독자에 직접 먹인다 — 실제 사건과 같은 payload."""
    body: dict[str, Any] = {
        "payment": row.pk,
        "order_ref": row.order_ref,
        "amount": row.amount,
        "currency": row.currency,
        "cancelled_amount": 0,
    }
    with with_tenant(store.hanbit):
        envelope: EventEnvelope = emit(PAYMENT_PAID, payload=body, event_id=f"direct-{row.pk}")
        on_payment_paid(envelope)


def stock_down(store: Store, sku: Sku, stock: int) -> None:
    with with_tenant(store.hanbit):
        Sku.objects.filter(pk=sku.pk).update(stock=stock)


def sales(store: Store) -> int:
    with with_tenant(store.hanbit):
        return StockMovement.objects.filter(cause="sale").count()


def refunds() -> int:
    return Refund._base_manager.count()  # check_tenancy: allow — 시험이 전체를 센다


def processed(count: int) -> bool:
    return ProcessedEvent.objects.filter(group=GROUP).count() == count


def audited(order: Order, action: str) -> int:
    return AuditEvent.objects.filter(target_id=order.pk, action=action).count()


def test_oversold_transition_audit_and_processed_event_commit_together(
    store: Store, caplog: pytest.LogCaptureFixture
) -> None:
    order = store.order((store.note, 2))
    payment = store.pay(order)
    stock_down(store, store.note, 1)
    with caplog.at_level(logging.WARNING, logger="sandcorp_kit.ops"):
        store.deliver()

    after = store.reload(order)
    assert (after.status, after.payment_id) == ("refund_required", payment.pk)
    assert audited(order, "commerce.order.oversold") >= 1
    assert processed(1)  # 같은 트랜잭션 — 전이와 함께 남았다
    assert any("commerce.order.oversold" in message for message in caplog.messages)
    assert sales(store) == 0
    assert store.stock(store.note) == 1


def test_oversold_second_sku_short_undoes_the_first_and_leaves_no_sale(store: Store) -> None:
    first, second = sorted([store.pen, store.note], key=lambda sku: sku.pk)
    order = store.order((first, 1), (second, 1))
    store.pay(order)
    before = store.stock(first)
    stock_down(store, second, 0)
    store.deliver()

    assert store.reload(order).status == "refund_required"
    assert store.stock(first) == before
    assert sales(store) == 0
    assert processed(1)


def test_oversold_never_starts_a_refund(store: Store) -> None:
    order = store.order((store.note, 2))
    store.pay(order)
    stock_down(store, store.note, 0)
    store.deliver()
    store.deliver()  # 다시 돌려도 달라지지 않는다

    assert store.reload(order).status == "refund_required"
    assert refunds() == 0
    assert PG.cancel_effects == 0
    assert audited(order, "commerce.order.oversold") >= 1


def test_late_payment_alerts_and_never_starts_a_refund(
    store: Store, caplog: pytest.LogCaptureFixture
) -> None:
    order = store.order((store.pen, 2))
    payment = store.pay(order)
    with with_tenant(store.hanbit):
        Order.objects.filter(pk=order.pk).update(status="cancelled")  # 결제 전에 취소됐다
    with caplog.at_level(logging.WARNING, logger="sandcorp_kit.ops"):
        store.deliver()

    after = store.reload(order)
    assert (after.status, after.payment_id) == ("refund_required", payment.pk)
    assert audited(order, "commerce.order.late_paid") >= 1
    assert any("commerce.order.late_paid" in message for message in caplog.messages)
    assert processed(1)
    assert refunds() == 0
    assert PG.cancel_effects == 0
    assert sales(store) == 0
    assert store.stock(store.pen) == 5


def test_extra_payment_alerts_and_leaves_the_order(
    store: Store, caplog: pytest.LogCaptureFixture
) -> None:
    order = store.order((store.pen, 2))
    first = store.pay(order)
    store.deliver()
    assert store.reload(order).payment_id == first.pk
    # 다른 주문의 결제를 같은 주문의 추가 결제로 쓴다
    extra = store.pay(store.order((store.pen, 2)))
    with with_tenant(store.hanbit):
        Payment.objects.filter(pk=extra.pk).update(order_ref=f"ord:{order.pk}", attempt=2)
        extra = Payment.objects.get(pk=extra.pk)
    with caplog.at_level(logging.WARNING, logger="sandcorp_kit.ops"):
        handle_paid(store, extra)

    after = store.reload(order)
    assert (after.status, after.payment_id) == ("paid", first.pk)
    assert audited(order, "commerce.order.payment_conflict") >= 1
    assert any("commerce.order.payment_conflict" in message for message in caplog.messages)
    assert refunds() == 0
    assert PG.cancel_effects == 0
    assert sales(store) == 1  # 첫 결제의 차감뿐 — 추가 결제로는 더 줄지 않는다
