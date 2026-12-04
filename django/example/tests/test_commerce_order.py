"""데모 시나리오 — 상품 주문 → fake 결제 → 주문 `paid`·재고 감소(spec/modules/commerce.md 「데모」).

직원이 옵션 없는 상품(SKU 하나)을 주문하고 웹 세션으로 결제를 시작·승인한다. `payments.payment.paid`
구독자가 주문을 `paid` 로 옮기며 재고를 한 번만 줄인다. 모두 fake 어댑터로 돈다.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest
from django.test import Client

from sandcorp_kit.commerce.models import Order, OrderLine, Product, Sku, StockMovement
from sandcorp_kit.commerce.service import create_order
from sandcorp_kit.core import worker
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import Rejected
from sandcorp_kit.core.models import Membership, Outbox, Tenant
from sandcorp_kit.payments import fake
from sandcorp_kit.payments.models import Payment
from tests.payments_helpers import principal
from tests.people import login, member
from tests.shared_rows import shared_fixture

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse as Response

pytestmark = pytest.mark.django_db

NOON = datetime(2026, 3, 10, 3, 0, tzinfo=UTC)
HANBIT = {"X-Tenant": "hanbit"}
PG = fake.PG


@dataclass
class World:
    hanbit: Tenant
    staff: Membership
    sku: Sku  # 옵션 없는 상품, 재고 5, 1,000원


def _build_world() -> World:
    with use_clock(FixedClock(NOON)):
        hanbit = Tenant.objects.create(slug="hanbit", name="한빛")
        staff = member(hanbit, "teacher", "staff")
        with with_tenant(hanbit):
            product = Product.objects.create(name="볼펜", created_at=NOON)
            sku = Sku.objects.create(product=product, name="", price=1000, stock=5)
        return World(hanbit, staff, sku)


@contextmanager
def _enter_world(world: World) -> Iterator[World]:
    PG.reset()
    with use_clock(FixedClock(NOON)):
        yield world
    PG.reset()


world = shared_fixture(_build_world, _enter_world, name="world")


def order_as_staff(world: World, *quantities: int) -> Order:
    who = principal(world.hanbit, "commerce.order", user=str(world.staff.user.pk))
    with with_tenant(world.hanbit):
        return create_order(who, [{"sku": world.sku.pk, "quantity": q} for q in quantities])


def post(client: Client, path: str, data: object) -> Response:
    return client.post(path, data=data, content_type="application/json", headers=HANBIT)


def pay(world: World, order: Order) -> Payment:
    """웹 세션으로 결제를 시작하고 PG 승인까지 끝낸다(사건은 아직 배달 전)."""
    client = login(world.staff)
    made = post(
        client,
        "/kit/payments/prepare",
        {"order_ref": f"ord:{order.pk}", "gateway": "toss", "amount": 1},
    )
    assert made.status_code == 201, made.content
    payment = made.json()["payment"]
    assert payment["amount"] == order.total  # 본문의 amount 1 은 무시된다
    done = post(
        client,
        f"/kit/payments/payments/{payment['id']}/complete",
        {"paymentKey": "pk-1", "orderId": payment["id"], "amount": str(order.total)},
    )
    assert done.status_code == 200, done.content
    assert done.json()["status"] == "paid"
    with with_tenant(world.hanbit):
        return Payment.objects.get(pk=payment["id"])


def reload(world: World, order: Order) -> Order:
    with with_tenant(world.hanbit):
        return Order.objects.get(pk=order.pk)


def stock(world: World) -> int:
    with with_tenant(world.hanbit):
        return Sku.objects.get(pk=world.sku.pk).stock


def test_paid_order_reduces_stock(world: World) -> None:
    order = order_as_staff(world, 2)
    assert (order.status, order.total, stock(world)) == ("pending_payment", 2000, 5)
    payment = pay(world, order)
    assert stock(world) == 5  # 결제 사건이 배달되기 전에는 그대로
    worker.run_once("w1")

    after = reload(world, order)
    assert (after.status, after.payment_id) == ("paid", payment.pk)
    assert stock(world) == 3
    with with_tenant(world.hanbit):
        [move] = StockMovement.objects.all()
    assert (move.order_id, move.delta, move.cause) == (order.pk, -2, "sale")


def test_same_payment_event_redelivered_keeps_stock(world: World) -> None:
    order = order_as_staff(world, 2)
    pay(world, order)
    worker.run_once("w1")
    Outbox.objects.update(status="pending", finished_at=None, attempts=0, locked_until=None)
    worker.run_once("w1")

    assert stock(world) == 3
    assert reload(world, order).status == "paid"
    with with_tenant(world.hanbit):
        assert StockMovement.objects.count() == 1


@pytest.mark.parametrize("quantity", [0, -1])
def test_zero_or_negative_quantity_is_rejected(world: World, quantity: int) -> None:
    who = principal(world.hanbit, "commerce.order", user=str(world.staff.user.pk))
    with with_tenant(world.hanbit), pytest.raises(Rejected) as caught:
        create_order(who, [{"sku": world.sku.pk, "quantity": quantity}])
    assert caught.value.fields == {"lines.0.quantity": ["invalid_quantity"]}
    with with_tenant(world.hanbit):
        assert Order.objects.count() == 0


def test_same_sku_lines_become_one_line(world: World) -> None:
    order = order_as_staff(world, 2, 1)
    with with_tenant(world.hanbit):
        rows = list(OrderLine.objects.filter(order=order))
    assert [(row.sku_id, row.quantity) for row in rows] == [(world.sku.pk, 3)]
    assert order.total == 3000


def test_unpaid_order_is_left_alone(world: World) -> None:
    order = order_as_staff(world, 2)
    worker.run_once("w1")
    assert (reload(world, order).status, stock(world)) == ("pending_payment", 5)
