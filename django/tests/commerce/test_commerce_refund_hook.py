"""M9 환불 정책 훅과 주문 닫기 구독자 — 키트는 환불을 시작하지 않고, 운영자의 환불만 거른다
(규약: spec/modules/commerce.md 「환불」, spec/modules/payments.md 「환불 정책 훅」)."""

from __future__ import annotations

import itertools
import logging
from datetime import timedelta
from typing import Any

import pytest

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.commerce.models import Order, Sku, StockMovement
from sandcorp_kit.commerce.service import ORDER_REFUNDED
from sandcorp_kit.commerce.subscribers import on_refund_completed
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import Conflict, NeedsHuman, Rejected
from sandcorp_kit.core.events import EventEnvelope, emit
from sandcorp_kit.core.ext.testing import for_this_test
from sandcorp_kit.core.models import ProcessedEvent, Tenant
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.core.transitions import IllegalTransition
from sandcorp_kit.payments import fake, service
from sandcorp_kit.payments.errors import GatewayRejected, RefundNotAllowed
from sandcorp_kit.payments.models import Payment, Refund
from sandcorp_kit.payments.orders import RESOLVERS
from sandcorp_kit.payments.orders import Order as PayOrder
from sandcorp_kit.payments.policy import POLICIES, refund_policy
from sandcorp_kit.payments.service import REFUND_COMPLETED
from tests.commerce_helpers import Store, build_store, enter_store
from tests.payments_helpers import principal, result
from tests.shared_rows import shared_fixture

pytestmark = pytest.mark.django_db

PG = fake.PG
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


def operator(store: Store) -> Principal:
    return principal(
        store.hanbit, "payments.refund", "payments.read", "payments.pay", user="operator"
    )


def paid_order(store: Store, *lines: tuple[Sku, int]) -> tuple[Order, Payment]:
    """주문 → 결제 승인 → 사건 배달까지 끝난 `paid` 주문."""
    order = store.order(*(lines or ((store.pen, 2),)))
    payment = store.pay(order)
    store.deliver()
    assert store.reload(order).status == "paid"
    return order, payment


def other_kind_payment(store: Store, ident: str = "7", amount: int = 10000) -> Payment:
    """키트 주문이 아닌 종류(`order:`)의 승인된 결제."""
    for_this_test(RESOLVERS.override({"order": lambda who, key: PayOrder(amount, f"주문 {key}")}))
    with with_tenant(store.hanbit):
        row = service.prepare(operator(store), f"order:{ident}", gateway="toss").payment
        return service.complete(operator(store), row.pk, result(row))


def set_order(store: Store, order: Order, **fields: Any) -> None:
    with with_tenant(store.hanbit):
        Order.objects.filter(pk=order.pk).update(**fields)


def request(
    store: Store, payment: Payment, *, amount: int | None = None, key: str = "k1"
) -> Refund:
    with with_tenant(store.hanbit):
        return service.request_refund(
            operator(store),
            payment.pk,
            amount=payment.amount if amount is None else amount,
            reason="운영자 환불",
            idempotency_key=key,
        )


def refund_rows() -> int:
    return Refund._base_manager.count()  # check_tenancy: allow


def completed_event(
    store: Store, payment_id: str, *, tenant: Tenant | None = None
) -> EventEnvelope:
    with with_tenant(tenant or store.hanbit):
        return emit(
            REFUND_COMPLETED,
            payload={"refund": f"r{next(_counter)}", "payment": payment_id, "amount": 1},
            event_id=f"direct-{next(_counter)}",
        )


def close(store: Store, envelope: EventEnvelope, tenant: Tenant | None = None) -> None:
    with with_tenant(tenant or store.hanbit):
        on_refund_completed(envelope)


def order_actions(action: str) -> list[AuditEvent]:
    return list(AuditEvent.objects.filter(action=action).order_by("id"))


# ── 훅: 허용 ─────────────────────────────────────────────────────────────


def test_full_refund_of_a_paid_order_is_allowed(store: Store) -> None:
    _, payment = paid_order(store)
    done = request(store, payment)
    assert (done.status, done.amount) == ("completed", payment.amount)
    assert PG.cancel_effects == 1


def test_full_refund_of_a_refund_required_order_is_allowed(store: Store) -> None:
    order = store.order((store.note, 2))
    payment = store.pay(order)
    with with_tenant(store.hanbit):
        Sku.objects.filter(pk=store.note.pk).update(stock=0)
    store.deliver()
    assert store.reload(order).status == "refund_required"
    assert request(store, payment).status == "completed"


def test_full_refund_of_an_extra_payment_is_allowed(store: Store) -> None:
    order, payment = paid_order(store)
    other = store.order((store.pen, 1))
    extra = store.pay(other)  # 같은 주문 번호가 아닌 별도 결제를 추가 결제로 쓴다
    with with_tenant(store.hanbit):
        Payment.objects.filter(pk=extra.pk).update(order_ref=f"ord:{order.pk}", attempt=2)
    assert store.reload(order).payment_id == payment.pk
    assert request(store, extra).status == "completed"
    assert store.reload(order).status == "paid"  # 훅은 쓰지 않는다


def test_a_payment_of_another_kind_of_order_is_not_judged(store: Store) -> None:
    paid = other_kind_payment(store)
    done = request(store, paid, amount=paid.amount // 2)  # 부분 환불도 훅이 막지 않는다
    assert done.status == "completed"


# ── 훅: 거절 — 환불 행도 PG 호출도 없다 ──────────────────────────────────────


def test_partial_refund_of_an_order_payment_is_rejected(store: Store) -> None:
    _, payment = paid_order(store)
    with pytest.raises(Rejected) as caught:
        request(store, payment, amount=payment.amount - 1)
    assert caught.value.code == "full_refund_only"
    assert caught.value.fields == {"amount": ["full_refund_only"]}
    assert refund_rows() == 0
    assert PG.cancel_effects == 0


def test_refund_before_the_order_is_bound_is_rejected(store: Store) -> None:
    order = store.order((store.pen, 1))
    payment = store.pay(order)  # 승인됐지만 사건이 아직 배달되지 않아 주문에 결제가 묶이지 않았다
    with pytest.raises(RefundNotAllowed) as caught:
        request(store, payment)
    assert caught.value.extra["reason"] == "order_unbound"
    assert refund_rows() == 0
    assert PG.cancel_effects == 0
    assert store.reload(order).status == "pending_payment"


@pytest.mark.parametrize("status", ["fulfilled", "refunded"])
def test_refund_of_a_closed_order_is_a_conflict(store: Store, status: str) -> None:
    order, payment = paid_order(store)
    set_order(store, order, status=status)
    with pytest.raises(IllegalTransition) as caught:
        request(store, payment)
    assert isinstance(caught.value, Conflict)
    assert refund_rows() == 0
    assert PG.cancel_effects == 0


def test_refund_of_a_payment_whose_order_is_missing_is_rejected(store: Store) -> None:
    _, payment = paid_order(store)
    with with_tenant(store.hanbit):
        Payment.objects.filter(pk=payment.pk).update(order_ref="ord:없는주문")
    with pytest.raises(RefundNotAllowed) as caught:
        request(store, payment)
    assert caught.value.extra["reason"] == "order_missing"
    assert refund_rows() == 0


# ── 훅: 호출 시점 ────────────────────────────────────────────────────────


def test_hook_is_not_called_again_for_an_idempotent_re_request(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, payment = paid_order(store)
    calls: list[int] = []
    from sandcorp_kit.payments.policy import check_refund as real

    def spy(row: Payment, amount: int) -> None:
        calls.append(amount)
        real(row, amount)

    monkeypatch.setattr(service, "check_refund", spy)
    PG.fail("cancel", "transient")
    with pytest.raises(Exception, match=r".") as first:
        request(store, payment)
    assert "Transient" in type(first.value).__name__
    assert len(calls) == 1
    done = request(store, payment)  # 같은 멱등 키
    assert done.status == "completed"
    assert len(calls) == 1
    assert refund_rows() == 1


def test_hook_writes_nothing(store: Store) -> None:
    order, payment = paid_order(store)
    before = (store.reload(order).status, AuditEvent.objects.count(), refund_rows())
    with with_tenant(store.hanbit):
        row = Payment.objects.get(pk=payment.pk)
        from sandcorp_kit.commerce.refunds import check_order_refund

        check_order_refund(row, row.amount)
    assert (store.reload(order).status, AuditEvent.objects.count(), refund_rows()) == before


def test_a_policy_registered_in_payments_alone_can_refuse() -> None:
    """정책 장치는 M9 안의 것이다 — 주문 모듈 없이도 등록하고 거절할 수 있다."""
    seen: list[int] = []

    def deny(payment: Payment, amount: int) -> None:
        seen.append(amount)
        raise RefundNotAllowed("점검 중", extra={"reason": "maintenance"})

    from sandcorp_kit.payments.policy import check_refund

    with POLICIES.override({"zz-deny": deny}), pytest.raises(RefundNotAllowed):
        check_refund(Payment(order_ref="x:1", amount=10), 10)
    assert seen == [10]
    assert "zz-deny" not in POLICIES.all()
    assert callable(refund_policy)


# ── 환불 실패·응답 유실 ──────────────────────────────────────────────────


def test_failed_refund_leaves_the_order_and_can_be_requested_again(store: Store) -> None:
    order, payment = paid_order(store)
    PG.fail("cancel", "reject:NOT_CANCELABLE_AMOUNT")
    with pytest.raises(GatewayRejected):
        request(store, payment, key="k1")
    assert Refund._base_manager.get().status == "failed"  # check_tenancy: allow
    store.deliver()
    assert store.reload(order).status == "paid"
    assert request(store, payment, key="k2").status == "completed"


def test_pg_success_with_a_lost_response_cancels_once_on_retry(store: Store) -> None:
    order, payment = paid_order(store)
    PG.fail("cancel", "lost")  # PG 에서는 취소됐는데 응답을 잃음
    PG.fail("fetch", "transient")  # 확정 재조회도 실패 → unknown
    first = request(store, payment, key="k1")
    assert first.status == "unknown"
    again = request(store, payment, key="k1")  # 같은 멱등 키 재요청
    assert again.pk == first.pk
    with with_tenant(store.hanbit):
        service.refetch_open()
    assert PG.cancel_effects == 1
    assert refund_rows() == 1
    store.deliver()
    assert store.reload(order).status == "refunded"


# ── 구독자: 환불 완료 → 주문 refunded ─────────────────────────────────────


@pytest.mark.parametrize("oversold", [False, True])
def test_completed_full_refund_closes_the_order(
    store: Store, emitted: list[tuple[str, dict[str, Any]]], oversold: bool
) -> None:
    if oversold:
        order = store.order((store.note, 2))
        payment = store.pay(order)
        with with_tenant(store.hanbit):
            Sku.objects.filter(pk=store.note.pk).update(stock=0)
        store.deliver()
        sku, left = store.note, 0
    else:
        order, payment = paid_order(store)
        sku, left = store.pen, 3
    request(store, payment)
    store.deliver()

    after = store.reload(order)
    assert (after.status, after.payment_id) == ("refunded", payment.pk)
    assert store.stock(sku) == left  # 재고는 그대로 — 되돌리기는 운영자 몫
    assert [name for name, _ in emitted if name == ORDER_REFUNDED] == [ORDER_REFUNDED]
    [row] = order_actions("commerce.order.refunded")
    assert row.target_id == order.pk
    with with_tenant(store.hanbit):
        assert ProcessedEvent.objects.filter(group="commerce.order_refunded").count() == 1


def test_stock_ledger_is_not_touched_by_the_close(store: Store) -> None:
    _, payment = paid_order(store)
    with with_tenant(store.hanbit):
        before = list(StockMovement.objects.values_list("id", flat=True))
    request(store, payment)
    store.deliver()
    with with_tenant(store.hanbit):
        assert list(StockMovement.objects.values_list("id", flat=True)) == before


def test_redelivery_of_the_close_is_quiet(
    store: Store, emitted: list[tuple[str, dict[str, Any]]]
) -> None:
    order, payment = paid_order(store)
    request(store, payment)
    envelope = completed_event(store, payment.pk)
    close(store, envelope)
    close(store, envelope)
    assert store.reload(order).status == "refunded"
    assert len(order_actions("commerce.order.refunded")) == 1
    assert [name for name, _ in emitted].count(ORDER_REFUNDED) == 1


def test_a_partial_sum_of_completed_refunds_needs_a_human(store: Store) -> None:
    order, payment = paid_order(store)
    request(store, payment)
    with with_tenant(store.hanbit):
        Refund.objects.filter(payment=payment).update(amount=payment.amount - 1)
    with pytest.raises(NeedsHuman):
        close(store, completed_event(store, payment.pk))
    assert store.reload(order).status == "paid"


def test_a_fulfilled_order_with_a_completed_refund_needs_a_human(store: Store) -> None:
    order, payment = paid_order(store)
    request(store, payment)
    set_order(store, order, status="fulfilled")
    with pytest.raises(NeedsHuman):
        close(store, completed_event(store, payment.pk))
    assert store.reload(order).status == "fulfilled"


def test_close_of_an_unknown_payment_needs_a_human(store: Store) -> None:
    with pytest.raises(NeedsHuman):
        close(store, completed_event(store, "없는결제"))


def test_close_without_a_payment_id_needs_a_human(store: Store) -> None:
    with with_tenant(store.hanbit):
        envelope = emit(REFUND_COMPLETED, payload={"refund": "r"}, event_id="no-payment")
    with pytest.raises(NeedsHuman):
        close(store, envelope)


def test_a_refund_of_an_extra_payment_leaves_the_order(
    store: Store, caplog: pytest.LogCaptureFixture
) -> None:
    order, _ = paid_order(store)
    extra = store.pay(store.order((store.pen, 1)))
    with with_tenant(store.hanbit):
        Payment.objects.filter(pk=extra.pk).update(order_ref=f"ord:{order.pk}", attempt=2)
    request(store, extra)
    with caplog.at_level(logging.WARNING, logger="sandcorp_kit.ops"):
        close(store, completed_event(store, extra.pk))
    assert store.reload(order).status == "paid"
    [skipped] = order_actions("commerce.order.refund_skipped")
    assert skipped.meta["reason"] == "extra_payment"
    assert any("extra_payment" in message for message in caplog.messages)


def test_an_unbound_order_is_left_alone(store: Store) -> None:
    order = store.order((store.pen, 1))
    payment = store.pay(order)  # 결속 전
    close(store, completed_event(store, payment.pk))
    assert store.reload(order).status == "pending_payment"
    [skipped] = order_actions("commerce.order.refund_skipped")
    assert skipped.meta["reason"] == "order_unbound"


def test_a_refund_of_another_tenants_payment_is_skipped(store: Store) -> None:
    order, payment = paid_order(store)
    request(store, payment)
    close(store, completed_event(store, payment.pk, tenant=store.dasom), tenant=store.dasom)
    assert store.reload(order).status == "paid"
    [skipped] = order_actions("commerce.order.refund_skipped")
    assert skipped.meta["reason"] == "tenant_mismatch"


def test_a_refund_of_a_payment_of_another_kind_is_ignored(store: Store) -> None:
    row = other_kind_payment(store, "9")
    close(store, completed_event(store, row.pk))
    assert order_actions("commerce.order.refund_skipped") == []
    assert order_actions("commerce.order.refunded") == []


# ── M9 재조회 알림 조건 ──────────────────────────────────────────────────


def _unknown_refund_after(store: Store, hours: int) -> tuple[Payment, FixedClock]:
    clock = FixedClock()
    with use_clock(clock):
        _, payment = paid_order(store)
        PG.fail("cancel", "uncertain")
        refund = request(store, payment)
        assert refund.status == "unknown"
        PG.fail("cancel", "")
        clock.advance(int(timedelta(hours=hours).total_seconds()))
    return payment, clock


def test_an_unknown_refund_older_than_24_hours_alerts_even_on_a_paid_payment(
    store: Store, caplog: pytest.LogCaptureFixture
) -> None:
    payment, clock = _unknown_refund_after(store, 25)
    PG.fail("fetch", "transient")  # 재조회로 해소되지 않는 동안
    with (
        use_clock(clock),
        caplog.at_level(logging.ERROR, logger="sandcorp_kit.ops"),
        with_tenant(store.hanbit),
    ):
        assert Payment.objects.get(pk=payment.pk).status == "paid"
        report = service.refetch_open()
    assert report.stuck == 1
    assert any("24시간" in r.getMessage() and "환불" in r.getMessage() for r in caplog.records)


def test_an_unknown_refund_younger_than_24_hours_does_not_alert(
    store: Store, caplog: pytest.LogCaptureFixture
) -> None:
    _, clock = _unknown_refund_after(store, 2)
    PG.fail("fetch", "transient")
    with (
        use_clock(clock),
        caplog.at_level(logging.ERROR, logger="sandcorp_kit.ops"),
        with_tenant(store.hanbit),
    ):
        report = service.refetch_open()
    assert report.stuck == 0
    assert not any("24시간" in r.getMessage() for r in caplog.records)
