"""결제 승인 구독자 — 재고는 한 번만 줄고, 모자라면 되돌려 환불 대기로 옮기며, 어긋난 사건은
사람에게 넘긴다(규약: spec/modules/commerce.md 「결제 승인 구독자」)."""

from __future__ import annotations

import itertools
import logging
from typing import Any

import pytest
from django.db import OperationalError

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.commerce import service as commerce_service
from sandcorp_kit.commerce import subscribers
from sandcorp_kit.commerce.models import ImmutableRow, Order, Sku, StockMovement
from sandcorp_kit.commerce.service import (
    ORDER_LATE_PAID,
    ORDER_OVERSOLD,
    ORDER_PAID,
)
from sandcorp_kit.commerce.subscribers import on_payment_paid
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import NeedsHuman, NotPermitted, Transient
from sandcorp_kit.core.events import EventEnvelope, emit
from sandcorp_kit.core.models import Outbox, Tenant
from sandcorp_kit.payments.models import Payment
from sandcorp_kit.payments.service import PAYMENT_PAID
from tests.commerce_helpers import Store, build_store, enter_store
from tests.shared_rows import shared_fixture

pytestmark = pytest.mark.django_db

_counter = itertools.count(1)


store = shared_fixture(build_store, enter_store, name="store")


@pytest.fixture
def emitted(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict[str, Any]]]:
    seen: list[tuple[str, dict[str, Any]]] = []

    def spy(name: str, **kwargs: Any) -> object:
        seen.append((name, kwargs))
        return emit(name, **kwargs)

    monkeypatch.setattr("sandcorp_kit.commerce.subscribers.emit", spy)
    return seen


def paid_event(
    store: Store, row: Payment, tenant: Tenant | None = None, **payload: Any
) -> EventEnvelope:
    """`payments.payment.paid` 봉투 — 실제 사건과 같은 payload 에 필요한 칸만 바꾼다."""
    body: dict[str, Any] = {
        "payment": row.pk,
        "order_ref": row.order_ref,
        "amount": row.amount,
        "currency": row.currency,
        "cancelled_amount": 0,
    } | payload
    with with_tenant(tenant or store.hanbit):
        return emit(PAYMENT_PAID, payload=body, event_id=f"direct-{next(_counter)}")


def handle(store: Store, envelope: EventEnvelope, tenant: Tenant | None = None) -> None:
    with with_tenant(tenant or store.hanbit):
        on_payment_paid(envelope)


def movements(store: Store) -> list[StockMovement]:
    with with_tenant(store.hanbit):
        return list(StockMovement.objects.order_by("sku_id"))


def actions(order: Order) -> list[str]:
    return list(
        AuditEvent.objects.filter(target_id=order.pk)
        .order_by("id")
        .values_list("action", flat=True)
    )


def names(emitted: list[tuple[str, dict[str, Any]]]) -> list[str]:
    return [name for name, _ in emitted]


# ── 성공 ─────────────────────────────────────────────────────────────────


def test_paid_event_marks_order_paid_and_deducts_stock(
    store: Store, emitted: list[tuple[str, dict[str, Any]]]
) -> None:
    order = store.order((store.pen, 2))
    payment = store.pay(order)
    store.deliver()

    after = store.reload(order)
    assert (after.status, after.payment_id) == ("paid", payment.pk)
    assert store.stock(store.pen) == 3
    with with_tenant(store.hanbit):
        assert Sku.objects.get(pk=store.pen.pk).stock_revision == 1
    [move] = movements(store)
    assert (move.order_id, move.sku_id, move.cause, move.delta) == (
        order.pk,
        store.pen.pk,
        "sale",
        -2,
    )
    assert move.dedupe_key == f"{payment.pk}:sale:{store.pen.pk}"
    assert names(emitted) == [ORDER_PAID]
    payload = emitted[0][1]["payload"]
    assert payload == {
        "order": order.pk,
        "payment": payment.pk,
        "total": 2000,
        "currency": "KRW",
    }
    assert "commerce.order.paid" in actions(order)


def test_every_line_is_deducted(store: Store) -> None:
    order = store.order((store.pen, 1), (store.note, 2))
    store.pay(order)
    store.deliver()
    assert (store.stock(store.pen), store.stock(store.note)) == (4, 0)
    assert len(movements(store)) == 2


def test_other_tenants_stock_is_untouched(store: Store) -> None:
    order = store.order((store.pen, 1))
    store.pay(order)
    store.deliver()
    with with_tenant(store.dasom):
        assert Order.objects.count() == 0


# ── 재전달·멱등 ───────────────────────────────────────────────────────────


def test_same_event_redelivered_changes_nothing(
    store: Store, emitted: list[tuple[str, dict[str, Any]]]
) -> None:
    order = store.order((store.pen, 2))
    store.pay(order)
    store.deliver()
    Outbox.objects.update(status="pending", finished_at=None, attempts=0, locked_until=None)
    store.deliver()  # 같은 사건을 처음부터 다시 — 처리 표(ProcessedEvent)가 막는다

    assert store.stock(store.pen) == 3
    assert len(movements(store)) == 1
    assert names(emitted) == [ORDER_PAID]
    assert actions(order).count("commerce.order.paid") == 1


def test_handler_called_again_with_the_same_payment_is_a_quiet_noop(
    store: Store, emitted: list[tuple[str, dict[str, Any]]]
) -> None:
    # 처리 표를 못 거치는 길(다른 사건 id 로 같은 결제)도 pay 의 조건과 유일 제약이 막는다 — ⓐ
    order = store.order((store.pen, 2))
    payment = store.pay(order)
    handle(store, paid_event(store, payment))
    handle(store, paid_event(store, payment))
    handle(store, paid_event(store, payment))

    assert store.stock(store.pen) == 3
    assert len(movements(store)) == 1
    assert names(emitted) == [ORDER_PAID]
    assert store.reload(order).status == "paid"


# ── 무시·거부 ─────────────────────────────────────────────────────────────


def test_other_kinds_of_order_ref_are_ignored(store: Store) -> None:
    order = store.order((store.pen, 1))
    payment = store.start(order)
    handle(store, paid_event(store, payment, order_ref="order:abc"))
    assert store.reload(order).status == "pending_payment"
    assert store.stock(store.pen) == 5


def test_non_string_order_ref_is_ignored(store: Store) -> None:
    order = store.order((store.pen, 1))
    payment = store.start(order)
    handle(store, paid_event(store, payment, order_ref=None))
    assert store.stock(store.pen) == 5


def test_missing_payment_id_needs_a_human(store: Store) -> None:
    order = store.order((store.pen, 1))
    payment = store.start(order)
    with pytest.raises(NeedsHuman):
        handle(store, paid_event(store, payment, payment=None))
    assert store.stock(store.pen) == 5


def test_unknown_payment_needs_a_human(store: Store) -> None:
    order = store.order((store.pen, 1))
    payment = store.start(order)
    with pytest.raises(NeedsHuman):
        handle(store, paid_event(store, payment, payment="no-such-payment"))
    assert store.reload(order).status == "pending_payment"


def test_event_for_another_order_than_the_payment_needs_a_human(store: Store) -> None:
    mine = store.order((store.pen, 1))
    other = store.order((store.note, 1))
    payment = store.start(mine)
    with pytest.raises(NeedsHuman):
        handle(store, paid_event(store, payment, order_ref=f"ord:{other.pk}"))
    assert (store.reload(mine).status, store.reload(other).status) == (
        "pending_payment",
        "pending_payment",
    )


def test_unknown_order_needs_a_human(store: Store) -> None:
    order = store.order((store.pen, 1))
    payment = store.start(order)
    with with_tenant(store.hanbit):
        Payment.objects.filter(pk=payment.pk).update(order_ref="ord:no-such-order")
    with pytest.raises(NeedsHuman):
        handle(store, paid_event(store, payment, order_ref="ord:no-such-order"))
    assert store.stock(store.pen) == 5


@pytest.mark.parametrize("field", ["amount", "currency"])
def test_amount_or_currency_mismatch_needs_a_human(store: Store, field: str) -> None:
    order = store.order((store.pen, 2))
    payment = store.start(order)
    wrong: dict[str, Any] = {"amount": 1999, "currency": "USD"}
    with with_tenant(store.hanbit):
        Payment.objects.filter(pk=payment.pk).update(**{field: wrong[field]})
    with pytest.raises(NeedsHuman):
        handle(store, paid_event(store, payment))
    after = store.reload(order)
    assert (after.status, after.payment_id) == ("pending_payment", None)
    assert store.stock(store.pen) == 5
    assert movements(store) == []


# ── 테넌트 ───────────────────────────────────────────────────────────────


def test_event_from_another_tenant_is_not_permitted(store: Store) -> None:
    order = store.order((store.pen, 1))
    payment = store.start(order)
    envelope = paid_event(store, payment, tenant=store.dasom)
    with pytest.raises(NotPermitted):
        handle(store, envelope, tenant=store.hanbit)
    assert store.stock(store.pen) == 5


def test_payment_of_another_tenant_is_not_permitted(store: Store) -> None:
    order = store.order((store.pen, 1))
    payment = store.start(order)
    envelope = paid_event(store, payment, tenant=store.dasom)
    with pytest.raises(NotPermitted):
        handle(store, envelope, tenant=store.dasom)  # 문맥은 다솜, 결제는 한빛
    assert store.stock(store.pen) == 5
    assert store.reload(order).status == "pending_payment"


def test_order_of_another_tenant_is_not_permitted(store: Store) -> None:
    order = store.order((store.pen, 1))
    payment = store.start(order)
    Order._base_manager.filter(pk=order.pk).update(tenant=store.dasom)
    with pytest.raises(NotPermitted):
        handle(store, paid_event(store, payment))
    assert store.stock(store.pen) == 5


# ── 재고 부족(초과 판매) ──────────────────────────────────────────────────


def stock_down(store: Store, sku: Sku, stock: int) -> None:
    with with_tenant(store.hanbit):
        Sku.objects.filter(pk=sku.pk).update(stock=stock)


def test_short_stock_moves_to_refund_required_without_deducting(
    store: Store,
    emitted: list[tuple[str, dict[str, Any]]],
    caplog: pytest.LogCaptureFixture,
) -> None:
    order = store.order((store.note, 2))
    payment = store.pay(order)
    stock_down(store, store.note, 1)  # 결제하는 사이 다른 주문이 먼저 가져갔다
    with caplog.at_level(logging.WARNING, logger="sandcorp_kit.ops"):
        store.deliver()

    after = store.reload(order)
    assert (after.status, after.payment_id) == ("refund_required", payment.pk)
    assert store.stock(store.note) == 1
    assert movements(store) == []
    assert names(emitted) == [ORDER_OVERSOLD]
    assert "commerce.order.oversold" in actions(order)
    assert any("commerce.order.oversold" in message for message in caplog.messages)
    assert "commerce.order.paid" not in actions(order)


def test_second_line_short_rolls_back_the_first_deduction(store: Store) -> None:
    first, second = sorted([store.pen, store.note], key=lambda sku: sku.pk)
    order = store.order((first, 1), (second, 1))
    payment = store.pay(order)
    stock_down(store, second, 0)
    before = store.stock(first)
    handle(store, paid_event(store, payment))

    after = store.reload(order)
    assert (after.status, after.payment_id) == ("refund_required", payment.pk)
    assert store.stock(first) == before  # 앞 줄 차감도 되돌아갔다
    assert store.stock(second) == 0
    assert movements(store) == []
    with with_tenant(store.hanbit):
        assert Sku.objects.get(pk=first.pk).stock_revision == 0


def test_oversold_event_redelivered_is_a_noop(
    store: Store, emitted: list[tuple[str, dict[str, Any]]]
) -> None:
    order = store.order((store.note, 2))
    payment = store.pay(order)
    stock_down(store, store.note, 0)
    handle(store, paid_event(store, payment))
    handle(store, paid_event(store, payment))
    assert store.reload(order).status == "refund_required"
    assert names(emitted) == [ORDER_OVERSOLD]


def test_alert_failure_does_not_block_the_event(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    order = store.order((store.note, 2))
    payment = store.pay(order)
    stock_down(store, store.note, 0)

    def broken(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("감사 저장소 장애")

    monkeypatch.setattr(commerce_service, "record", broken)  # 알림 쪽 기록만 깨진다
    handle(store, paid_event(store, payment))
    assert store.reload(order).status == "refund_required"


# ── 결속 분기 ⓑ ⓒ ⓓ ───────────────────────────────────────────────────────


def test_late_payment_on_cancelled_order_waits_for_refund(
    store: Store, emitted: list[tuple[str, dict[str, Any]]]
) -> None:
    order = store.order((store.pen, 2))
    payment = store.start(order)
    with with_tenant(store.hanbit):
        Order.objects.filter(pk=order.pk).update(status="cancelled")
    handle(store, paid_event(store, payment))

    after = store.reload(order)
    assert (after.status, after.payment_id) == ("refund_required", payment.pk)
    assert store.stock(store.pen) == 5
    assert movements(store) == []
    assert names(emitted) == [ORDER_LATE_PAID]
    assert "commerce.order.late_paid" in actions(order)


def test_payment_bound_to_another_payment_is_left_for_a_human(
    store: Store,
    emitted: list[tuple[str, dict[str, Any]]],
    caplog: pytest.LogCaptureFixture,
) -> None:
    order = store.order((store.pen, 2))
    payment = store.start(order)
    with with_tenant(store.hanbit):
        Order.objects.filter(pk=order.pk).update(payment_id="other-payment")
    with caplog.at_level(logging.WARNING, logger="sandcorp_kit.ops"):
        handle(store, paid_event(store, payment))

    after = store.reload(order)
    assert (after.status, after.payment_id) == ("pending_payment", "other-payment")
    assert store.stock(store.pen) == 5
    assert emitted == []
    assert "commerce.order.payment_conflict" in actions(order)
    assert any("commerce.order.payment_conflict" in message for message in caplog.messages)


@pytest.mark.parametrize("status", ["fulfilled", "refunded", "refund_required", "paid"])
def test_unbound_order_in_another_state_needs_a_human(store: Store, status: str) -> None:
    order = store.order((store.pen, 2))
    payment = store.start(order)
    with with_tenant(store.hanbit):
        Order.objects.filter(pk=order.pk).update(status=status)
    with pytest.raises(NeedsHuman):
        handle(store, paid_event(store, payment))
    assert store.stock(store.pen) == 5
    assert movements(store) == []


# ── 잠금 오류·불변 장부 ───────────────────────────────────────────────────


def test_lock_failure_becomes_transient(store: Store, monkeypatch: pytest.MonkeyPatch) -> None:
    order = store.order((store.pen, 1))
    payment = store.start(order)

    def deadlock(*_args: object, **_kwargs: object) -> None:
        raise OperationalError("deadlock detected")

    monkeypatch.setattr(subscribers, "_settle", deadlock)
    with pytest.raises(Transient):
        handle(store, paid_event(store, payment))


def test_stock_ledger_is_append_only(store: Store) -> None:
    order = store.order((store.pen, 2))
    store.pay(order)
    store.deliver()
    [move] = movements(store)
    move.delta = -99
    with pytest.raises(ImmutableRow):
        move.save()
    with pytest.raises(ImmutableRow):
        move.delete()
    with with_tenant(store.hanbit):
        assert StockMovement.objects.get(pk=move.pk).delta == -2


def test_stock_never_goes_below_zero_by_the_database(store: Store) -> None:
    from django.db import IntegrityError, transaction

    with with_tenant(store.hanbit), pytest.raises(IntegrityError), transaction.atomic():
        Sku.objects.filter(pk=store.pen.pk).update(stock=-1)
