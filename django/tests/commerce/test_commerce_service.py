"""주문 만들기·결제 해석기 — 규칙이 서비스 한 자리에서 모든 길에 같게 적용되는지 본다
(규약: spec/modules/commerce.md). 금액은 서버가 정하고, 재고는 확인만 하며, 남의 주문은 못 판다."""

from __future__ import annotations

from typing import Any

import pytest

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.commerce.catalog import MONEY_MAX
from sandcorp_kit.commerce.models import Order, OrderLine, Sku
from sandcorp_kit.commerce.orders import resolve_order
from sandcorp_kit.commerce.service import ORDER_CREATED, create_order
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import (
    Conflict,
    InsufficientScope,
    NotFound,
    NotPermitted,
    Rejected,
)
from sandcorp_kit.core.events import emit
from sandcorp_kit.payments.errors import OrderNotPayable
from sandcorp_kit.payments.orders import RESOLVERS
from tests.commerce_helpers import Store, build_store, enter_store
from tests.payments_helpers import principal
from tests.shared_rows import shared_fixture

pytestmark = pytest.mark.django_db


store = shared_fixture(build_store, enter_store, name="store")


@pytest.fixture
def emitted(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    seen: list[str] = []

    def spy(name: str, **kwargs: Any) -> object:
        seen.append(name)
        return emit(name, **kwargs)

    monkeypatch.setattr("sandcorp_kit.commerce.service.emit", spy)
    return seen


def lines(sku: Sku, quantity: object) -> list[dict[str, object]]:
    return [{"sku": sku.pk, "quantity": quantity}]


def rejected(store: Store, payload: Any, **kwargs: Any) -> Rejected:
    with with_tenant(store.hanbit), pytest.raises(Rejected) as caught:
        create_order(store.buyer(), payload, **kwargs)
    return caught.value


# ── 수량 ─────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("quantity", [0, -1, -100, 1.5, "2", None, True, False, [1]])
def test_quantity_must_be_a_positive_integer(store: Store, quantity: object) -> None:
    error = rejected(store, lines(store.pen, quantity))
    assert error.code == "invalid_quantity"
    assert error.fields == {"lines.0.quantity": ["invalid_quantity"]}
    with with_tenant(store.hanbit):
        assert Order.objects.count() == 0


def test_bad_quantity_on_a_later_line_rejects_the_whole_order(store: Store) -> None:
    error = rejected(
        store,
        [{"sku": store.pen.pk, "quantity": 1}, {"sku": store.note.pk, "quantity": 0}],
    )
    assert error.fields == {"lines.1.quantity": ["invalid_quantity"]}
    with with_tenant(store.hanbit):
        assert Order.objects.count() == 0


def test_no_lines_is_rejected(store: Store) -> None:
    assert rejected(store, []).code == "required"


def test_missing_sku_id_is_rejected(store: Store) -> None:
    error = rejected(store, [{"quantity": 1}])
    assert error.fields == {"lines.0.sku": ["required"]}


# ── 합산·금액·스냅숏 ──────────────────────────────────────────────────────


def test_same_sku_lines_merge_into_one(store: Store) -> None:
    order = store.order((store.pen, 2), (store.pen, 1))
    with with_tenant(store.hanbit):
        rows = list(OrderLine.objects.filter(order=order))
    assert [(row.sku_id, row.quantity) for row in rows] == [(store.pen.pk, 3)]
    assert order.total == 3000


def test_merged_quantity_is_what_stock_is_checked_against(store: Store) -> None:
    # 재고 5 — 3 + 3 은 한 줄 6 이라 모자란다(줄마다 보면 통과한다)
    error = rejected(
        store,
        [{"sku": store.pen.pk, "quantity": 3}, {"sku": store.pen.pk, "quantity": 3}],
    )
    assert error.code == "out_of_stock"


def test_a_total_beyond_the_column_is_rejected_not_a_database_error(store: Store) -> None:
    with with_tenant(store.hanbit):
        Sku.objects.filter(pk=store.pen.pk).update(price=MONEY_MAX)
    error = rejected(store, lines(store.pen, 2))
    assert error.fields == {"lines": ["total_too_large"]}
    with with_tenant(store.hanbit):
        assert not Order.objects.exists()


def test_total_is_computed_from_server_prices(store: Store) -> None:
    order = store.order((store.pen, 2), (store.note, 1))
    assert (order.subtotal, order.adjustment_total, order.total) == (5000, 0, 5000)
    assert order.currency == "KRW"
    assert order.status == Order.Status.PENDING_PAYMENT
    assert order.buyer_id == "u1"


def test_client_supplied_amounts_are_ignored(store: Store) -> None:
    with with_tenant(store.hanbit):
        order = create_order(
            store.buyer(),
            [{"sku": store.pen.pk, "quantity": 1, "unit_price": 1, "total": 1}],
        )
    assert order.total == 1000


def test_lines_snapshot_names_and_prices(store: Store) -> None:
    order = store.order((store.note, 1))
    with with_tenant(store.hanbit):
        Sku.objects.filter(pk=store.note.pk).update(price=9999)
        line = OrderLine.objects.get(order=order)
    assert (line.product_name, line.option_name, line.unit_price) == ("공책", "A5", 3000)
    assert store.reload(order).total == 3000


def test_creating_an_order_does_not_touch_stock(store: Store) -> None:
    store.order((store.pen, 5))
    assert store.stock(store.pen) == 5


# ── 거부 ─────────────────────────────────────────────────────────────────


def test_out_of_stock_is_rejected(store: Store) -> None:
    error = rejected(store, lines(store.note, 3))  # 재고 2
    assert error.fields == {"lines.0.quantity": ["out_of_stock"]}


def test_exact_stock_is_allowed(store: Store) -> None:
    assert store.order((store.note, 2)).total == 6000


def test_inactive_sku_or_product_is_unavailable(store: Store) -> None:
    assert rejected(store, lines(store.inactive, 1)).code == "sku_unavailable"
    with with_tenant(store.hanbit):
        Sku.objects.filter(pk=store.pen.pk).update(active=False)
    assert rejected(store, lines(store.pen, 1)).code == "sku_unavailable"


def test_unknown_sku_is_unavailable(store: Store) -> None:
    assert rejected(store, [{"sku": "no-such-sku", "quantity": 1}]).code == "sku_unavailable"


def test_other_tenant_sku_is_unavailable(store: Store) -> None:
    with with_tenant(store.dasom):
        error_target = create_order  # 다솜 문맥에서는 한빛 SKU 가 보이지 않는다
        with pytest.raises(Rejected) as caught:
            error_target(store.buyer(tenant=store.dasom), lines(store.pen, 1))
    assert caught.value.code == "sku_unavailable"


@pytest.mark.parametrize("currency", ["USD", "krw", "", "JPY"])
def test_only_krw_is_accepted(store: Store, currency: str) -> None:
    assert rejected(store, lines(store.pen, 1), currency=currency).code == "unsupported_currency"
    with with_tenant(store.hanbit):
        assert Order.objects.count() == 0


def test_scope_is_required(store: Store) -> None:
    nobody = principal(store.hanbit, "payments.pay", user="u1")
    with with_tenant(store.hanbit), pytest.raises(InsufficientScope):
        create_order(nobody, lines(store.pen, 1))
    with with_tenant(store.hanbit):
        assert Order.objects.count() == 0


# ── 감사·사건 ─────────────────────────────────────────────────────────────


def test_creation_writes_audit_and_event(store: Store, emitted: list[str]) -> None:
    order = store.order((store.pen, 1))
    assert emitted == [ORDER_CREATED]
    row = AuditEvent.objects.get(action="commerce.order.created")
    assert (row.target_type, row.target_id) == ("order", order.pk)
    assert row.changes["status"] == [None, "pending_payment"]


def test_rejected_order_leaves_no_audit_or_event(store: Store, emitted: list[str]) -> None:
    rejected(store, lines(store.pen, 0))
    assert emitted == []
    assert not AuditEvent.objects.filter(action="commerce.order.created").exists()


# ── 결제 해석기 ───────────────────────────────────────────────────────────


def resolve(store: Store, who: Any, ident: str) -> Any:
    with with_tenant(store.hanbit):
        return resolve_order(who, ident)


def test_resolver_is_registered_for_ord() -> None:
    assert RESOLVERS.get("ord") is resolve_order


def test_resolver_returns_server_total_and_name(store: Store) -> None:
    order = store.order((store.pen, 2))
    payable = resolve(store, store.buyer(), order.pk)
    assert (payable.amount, payable.name, payable.currency) == (2000, "볼펜", "KRW")


def test_resolver_names_multi_line_orders(store: Store) -> None:
    order = store.order((store.pen, 1), (store.note, 1))
    name = resolve(store, store.buyer(), order.pk).name
    assert name.endswith(" 외 1건")
    assert name.split(" 외 ")[0] in {"볼펜", "공책"}


def test_resolver_cuts_long_names(store: Store) -> None:
    with with_tenant(store.hanbit):
        store.pen.product.name = "가" * 150
        store.pen.product.save()
    order = store.order((store.pen, 1))
    with with_tenant(store.hanbit):
        OrderLine.objects.filter(order=order).update(product_name="가" * 150)
    assert len(resolve(store, store.buyer(), order.pk).name) == 100


def test_resolver_refuses_someone_elses_order(store: Store) -> None:
    order = store.order((store.pen, 1))
    with pytest.raises(NotPermitted):
        resolve(store, store.buyer("u2"), order.pk)


def test_resolver_allows_a_manager(store: Store) -> None:
    order = store.order((store.pen, 1))
    assert resolve(store, store.manager(), order.pk).amount == 1000


def test_resolver_needs_the_order_scope(store: Store) -> None:
    order = store.order((store.pen, 1))
    with pytest.raises(InsufficientScope):
        resolve(store, principal(store.hanbit, "payments.pay", user="u1"), order.pk)


def test_resolver_unknown_order_is_not_found(store: Store) -> None:
    with pytest.raises(NotFound):
        resolve(store, store.buyer(), "no-such-order")


def test_resolver_hides_other_tenants_orders(store: Store) -> None:
    order = store.order((store.pen, 1))
    with with_tenant(store.dasom), pytest.raises(NotFound):
        resolve_order(store.buyer(tenant=store.dasom), order.pk)


@pytest.mark.parametrize(
    "status", ["paid", "cancelled", "fulfilled", "refund_required", "refunded"]
)
def test_resolver_only_pays_pending_orders(store: Store, status: str) -> None:
    order = store.order((store.pen, 1))
    with with_tenant(store.hanbit):
        Order.objects.filter(pk=order.pk).update(status=status)
    with pytest.raises(Conflict) as caught:
        resolve(store, store.buyer(), order.pk)
    assert caught.value.code == "order_not_payable"


def test_prepare_goes_through_the_resolver(store: Store) -> None:
    order = store.order((store.pen, 2))
    payment = store.start(order)
    assert (payment.order_ref, payment.amount, payment.currency) == (f"ord:{order.pk}", 2000, "KRW")


def test_prepare_refuses_a_paid_order(store: Store) -> None:
    order = store.order((store.pen, 1))
    with with_tenant(store.hanbit):
        Order.objects.filter(pk=order.pk).update(status="paid")
    with pytest.raises((OrderNotPayable, Conflict)):
        store.start(order)
