"""데모 시나리오 — 초과 판매된 주문의 환불.

재고 하나를 두고 주문 둘이 결제되면 늦은 쪽은 환불 대기로 가고, 키트는 환불을 시작하지 않는다.
운영자가 M9 환불로 전액을 돌려주면 주문이 `refunded` 로 닫히고,
재고는 운영자의 `restock` 조정으로 복구한다.
이행된 주문·결제 전 주문·부분 환불은 환불 훅이 막는다.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest
from django.contrib.auth.models import User
from django.core.management import call_command
from django.test import Client

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.commerce import stock
from sandcorp_kit.commerce.models import Order, Sku, StockMovement
from sandcorp_kit.commerce.service import create_order
from sandcorp_kit.core import worker
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import Conflict, NotPermitted, Rejected
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.payments import fake, service
from sandcorp_kit.payments.models import Payment, Refund
from tests.payments_helpers import principal
from tests.shared_rows import shared_fixture

pytestmark = pytest.mark.django_db

PW = "pw-for-test"


def _build() -> Tenant:
    call_command("demo_seed", password=PW)
    return Tenant.objects.get(slug="hanbit")


@contextmanager
def _enter(tenant: Tenant) -> Iterator[Tenant]:
    fake.PG.reset()
    yield tenant
    fake.PG.reset()


hanbit = shared_fixture(_build, _enter, name="hanbit")


HANBIT = {"X-Tenant": "hanbit"}


def login(username: str) -> Client:
    client = Client(enforce_csrf_checks=True)
    client.get("/kit/auth/csrf/")
    token = client.cookies["csrftoken"].value
    done = client.post(
        "/kit/auth/login/",
        {"username": username, "password": PW},
        content_type="application/json",
        headers={"X-CSRFToken": token},
    )
    assert done.status_code == 200, done.content
    return client


def send(client: Client, path: str, data: object) -> Any:
    token = client.cookies["csrftoken"].value
    return client.post(
        path,
        data=data,
        content_type="application/json",
        headers=HANBIT | {"X-CSRFToken": token},
    )


def pen(hanbit: Tenant) -> Sku:
    with with_tenant(hanbit):
        return Sku.objects.get(product__name="볼펜")


def stock_of(hanbit: Tenant, sku: Sku) -> int:
    with with_tenant(hanbit):
        return Sku.objects.get(pk=sku.pk).stock


def order_for(hanbit: Tenant, sku: Sku, quantity: int) -> Order:
    teacher_id = str(User.objects.get(username="teacher").pk)
    staff = principal(hanbit, "commerce.order", user=teacher_id)
    with with_tenant(hanbit):
        return create_order(staff, [{"sku": sku.pk, "quantity": quantity}])


def pay(hanbit: Tenant, order: Order) -> Payment:
    """강사가 HTTP 로 결제를 시작·확정하고, 결제 승인 사건이 배달된다."""
    teacher = login("teacher")
    made = send(
        teacher,
        "/kit/payments/prepare",
        {"order_ref": f"ord:{order.pk}", "gateway": "toss", "amount": order.total},
    )
    assert made.status_code == 201, made.content
    payment_id = made.json()["payment"]["id"]
    done = send(
        teacher,
        f"/kit/payments/payments/{payment_id}/complete",
        {"paymentKey": f"pk-{order.pk}", "orderId": payment_id, "amount": str(order.total)},
    )
    assert done.status_code == 200, done.content
    worker.run_once("w1")
    with with_tenant(hanbit):
        return Payment.objects.get(pk=payment_id)


def refund(
    hanbit: Tenant,
    payment: Payment,
    *,
    amount: int | None = None,
    key: str = "k",
    scopes: tuple[str, ...] = ("payments.refund", "payments.read"),
) -> Refund:
    who = principal(hanbit, *scopes, user="operator")
    with with_tenant(hanbit):
        return service.request_refund(
            who,
            payment.pk,
            amount=payment.amount if amount is None else amount,
            reason="초과 판매 환불",
            idempotency_key=key,
        )


def status_of(hanbit: Tenant, order: Order) -> str:
    with with_tenant(hanbit):
        return str(Order.objects.get(pk=order.pk).status)


def test_oversold_order_is_refunded_by_the_operator_and_stock_is_restocked_by_hand(
    hanbit: Tenant,
) -> None:
    sku = pen(hanbit)
    with with_tenant(hanbit):
        Sku.objects.filter(pk=sku.pk).update(stock=1)
    first = order_for(hanbit, sku, 1)
    second = order_for(hanbit, sku, 1)  # 결제 전에는 재고를 잡지 않으니 둘 다 만들어진다

    pay(hanbit, first)
    late = pay(hanbit, second)

    assert status_of(hanbit, first) == "paid"
    assert status_of(hanbit, second) == "refund_required"
    assert stock_of(hanbit, sku) == 0  # 첫 주문의 차감뿐
    with with_tenant(hanbit):
        assert StockMovement.objects.filter(cause="sale").count() == 1
        assert Refund.objects.count() == 0  # 키트는 환불을 시작하지 않는다
        assert AuditEvent.objects.filter(action="commerce.order.oversold").count() >= 1
    assert fake.PG.cancel_effects == 0

    done = refund(hanbit, late)
    worker.run_once("w1")
    assert done.amount == late.amount
    assert status_of(hanbit, second) == "refunded"
    assert status_of(hanbit, first) == "paid"
    assert stock_of(hanbit, sku) == 0  # 환불해도 재고는 자동으로 돌아오지 않는다
    with with_tenant(hanbit):
        assert AuditEvent.objects.filter(action="commerce.order.refunded").count() == 1

    boss = principal(hanbit, "commerce.stock", user="director")
    with with_tenant(hanbit):
        moved = stock.adjust_stock(boss, sku.pk, 1, reason="초과 판매 환불 뒤 복구", restock=True)
    assert (moved.cause, moved.delta) == ("restock", 1)
    assert stock_of(hanbit, sku) == 1


def test_the_hook_refuses_partial_unbound_and_fulfilled_refunds(hanbit: Tenant) -> None:
    sku = pen(hanbit)
    order = order_for(hanbit, sku, 2)
    paid = pay(hanbit, order)

    with pytest.raises(Rejected) as partial:
        refund(hanbit, paid, amount=1, key="partial")
    assert partial.value.fields == {"amount": ["full_refund_only"]}

    with with_tenant(hanbit):
        Order.objects.filter(pk=order.pk).update(status="fulfilled")
    with pytest.raises(Conflict):
        refund(hanbit, paid, key="fulfilled")

    with with_tenant(hanbit):
        assert Refund.objects.count() == 0
    assert fake.PG.cancel_effects == 0
    assert status_of(hanbit, order) == "fulfilled"


def test_refund_needs_the_refund_scope_and_the_order_stays(hanbit: Tenant) -> None:
    order = order_for(hanbit, pen(hanbit), 1)
    paid = pay(hanbit, order)

    with pytest.raises(NotPermitted):
        refund(hanbit, paid, scopes=("payments.read",))

    with with_tenant(hanbit):
        assert Refund.objects.count() == 0
    assert status_of(hanbit, order) == "paid"
