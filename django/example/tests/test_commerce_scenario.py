"""데모 시나리오 11번 — 교재 판매 한 바퀴(design.md §7).

상품 목록 → 장바구니 → 주문 → fake 결제 → `paid`·재고 차감 → 내 주문. 이어서 같은 결제 사건 재전달,
재고 1개를 두고 두 주문, 환불, 취소된 주문의 늦은 결제까지 한 시험에서 끝까지 간다.
판매 채널(fake)에는 상품·재고 동기화 기록이 남는다.
"""

from __future__ import annotations

import copy
from collections.abc import Iterator
from typing import Any

import pytest
from django.conf import settings
from django.contrib.auth.models import User
from django.core.management import call_command
from django.test import Client, override_settings

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.commerce import fake_channel
from sandcorp_kit.commerce.models import Order, Sku, StockMovement
from sandcorp_kit.commerce.subscribers import on_payment_paid, on_refund_completed
from sandcorp_kit.core import worker
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.events import emit
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.payments import fake, service
from sandcorp_kit.payments.models import Payment
from sandcorp_kit.payments.service import PAYMENT_PAID
from tests.payments_helpers import principal

pytestmark = pytest.mark.django_db

PW = "pw-for-test"
HANBIT = {"X-Tenant": "hanbit"}
CART = "/kit/commerce/cart"
ORDERS = "/kit/commerce/orders"


@pytest.fixture
def hanbit() -> Iterator[Tenant]:
    conf: dict[str, Any] = dict(copy.deepcopy(settings.SANDCORP_KIT))
    conf["SLOTS"] = {**conf.get("SLOTS", {}), "commerce.channel": {"market": "fake"}}
    fake.PG.reset()
    fake_channel.reset()
    with override_settings(SANDCORP_KIT=conf):
        call_command("demo_seed", password=PW)
        worker.run_once("w0")  # 시드가 쌓은 상품·재고 작업을 먼저 비운다
        yield Tenant.objects.get(slug="hanbit")
    fake.PG.reset()
    fake_channel.reset()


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


def send(client: Client, path: str, data: object | None = None) -> Any:
    token = client.cookies["csrftoken"].value
    return client.post(
        path,
        data={} if data is None else data,
        content_type="application/json",
        headers=HANBIT | {"X-CSRFToken": token},
    )


def read(client: Client, path: str) -> Any:
    return client.get(path, headers=HANBIT)


def sku_named(hanbit: Tenant, product: str, option: str = "") -> Sku:
    with with_tenant(hanbit):
        found = [s for s in Sku.objects.filter(product__name=product) if option in s.name]
    return found[0]


def stock_of(hanbit: Tenant, sku: Sku) -> int:
    with with_tenant(hanbit):
        return Sku.objects.get(pk=sku.pk).stock


def status_of(hanbit: Tenant, order_id: str) -> str:
    with with_tenant(hanbit):
        return str(Order.objects.get(pk=order_id).status)


def checkout(buyer: Client, sku: Sku, quantity: int) -> str:
    added = send(buyer, f"{CART}/items", {"sku": sku.pk, "quantity": quantity})
    assert added.status_code == 201, added.content
    done = send(buyer, f"{CART}/checkout")
    assert done.status_code == 201, done.content
    return str(done.json()["id"])


def prepare(buyer: Client, hanbit: Tenant, order_id: str) -> str:
    with with_tenant(hanbit):
        total = Order.objects.get(pk=order_id).total
    made = send(
        buyer,
        "/kit/payments/prepare",
        {"order_ref": f"ord:{order_id}", "gateway": "toss", "amount": total},
    )
    assert made.status_code == 201, made.content
    return str(made.json()["payment"]["id"])


def complete(hanbit: Tenant, buyer: Client, order_id: str, payment_id: str) -> Payment:
    with with_tenant(hanbit):
        total = Order.objects.get(pk=order_id).total
    done = send(
        buyer,
        f"/kit/payments/payments/{payment_id}/complete",
        {"paymentKey": f"pk-{order_id}", "orderId": payment_id, "amount": str(total)},
    )
    assert done.status_code == 200, done.content
    worker.run_once("w1")
    with with_tenant(hanbit):
        return Payment.objects.get(pk=payment_id)


def pay(hanbit: Tenant, buyer: Client, order_id: str) -> Payment:
    return complete(hanbit, buyer, order_id, prepare(buyer, hanbit, order_id))


def full_refund(hanbit: Tenant, payment: Payment, key: str) -> Any:
    who = principal(hanbit, "payments.refund", "payments.read", user="operator")
    with with_tenant(hanbit):
        done = service.request_refund(
            who, payment.pk, amount=payment.amount, reason="전액 환불", idempotency_key=key
        )
    worker.run_once("w1")
    return done


def test_scenario_11_textbook_sale_from_catalog_to_refund(hanbit: Tenant) -> None:
    buyer = login("teacher")

    # 상품 목록: 옵션 있는 교재(SKU 넷)와 옵션 없는 문구(SKU 하나).
    director = login("director")
    products = read(director, "/kit/commerce/products?sort=name").json()["items"]
    assert [p["name"] for p in products] == ["볼펜", "수학 교재"]
    counts = [
        len(read(director, f"/kit/commerce/products/{p['id']}").json()["skus"]) for p in products
    ]
    assert counts == [1, 4]

    book = sku_named(hanbit, "수학 교재", "중1")
    pen = sku_named(hanbit, "볼펜")
    book_stock, pen_stock = stock_of(hanbit, book), stock_of(hanbit, pen)

    # 장바구니: SKU 둘, 한 줄 수량 변경.
    assert send(buyer, f"{CART}/items", {"sku": book.pk, "quantity": 1}).status_code == 201
    assert send(buyer, f"{CART}/items", {"sku": pen.pk, "quantity": 2}).status_code == 201
    changed = send(buyer, f"{CART}/items/{book.pk}", {"quantity": 2})
    assert changed.status_code == 200
    assert changed.json()["total"] == 2 * book.price + 2 * pen.price

    # 주문: 줄에 이름·옵션·단가 스냅숏, 금액은 서버가 계산한다.
    made = send(buyer, f"{CART}/checkout")
    assert made.status_code == 201, made.content
    order_id = made.json()["id"]
    assert (made.json()["status"], made.json()["total"]) == (
        "pending_payment",
        2 * book.price + 2 * pen.price,
    )
    detail = read(buyer, f"{ORDERS}/{order_id}").json()
    assert {
        (line["product"], line["unit_price"], line["quantity"]) for line in detail["lines"]
    } == {
        ("수학 교재", book.price, 2),
        ("볼펜", pen.price, 2),
    }
    assert any(line["option"] for line in detail["lines"])
    assert read(buyer, CART).json()["lines"] == []
    assert stock_of(hanbit, book) == book_stock  # 결제 전에는 재고를 잡지 않는다

    # fake 결제 → paid·재고 차감·재고 기록 한 줄씩.
    paid = pay(hanbit, buyer, order_id)
    assert status_of(hanbit, order_id) == "paid"
    assert (stock_of(hanbit, book), stock_of(hanbit, pen)) == (book_stock - 2, pen_stock - 2)
    with with_tenant(hanbit):
        sales = StockMovement.objects.filter(order_id=order_id, cause="sale")
        assert sales.count() == 2

    # 내 주문에 보인다.
    mine = read(buyer, ORDERS).json()["items"]
    assert [(row["id"], row["status"]) for row in mine] == [(order_id, "paid")]

    # 같은 결제 완료 사건 한 번 더 → 재고 그대로.
    with with_tenant(hanbit):
        again = emit(
            PAYMENT_PAID,
            payload={
                "payment": paid.pk,
                "order_ref": paid.order_ref,
                "amount": paid.amount,
                "currency": paid.currency,
                "cancelled_amount": 0,
            },
            event_id="scenario-11-again",
        )
        on_payment_paid(again)
        on_payment_paid(again)
        assert StockMovement.objects.filter(order_id=order_id, cause="sale").count() == 2
    assert stock_of(hanbit, book) == book_stock - 2
    assert status_of(hanbit, order_id) == "paid"

    # 재고 1개짜리 SKU 를 두 주문이 결제 → 뒤 주문은 refund_required.
    with with_tenant(hanbit):
        Sku.objects.filter(pk=pen.pk).update(stock=1)
    first = checkout(buyer, pen, 1)
    second = checkout(buyer, pen, 1)
    pay(hanbit, buyer, first)
    late = pay(hanbit, buyer, second)
    assert status_of(hanbit, first) == "paid"
    assert status_of(hanbit, second) == "refund_required"
    assert stock_of(hanbit, pen) == 0
    with with_tenant(hanbit):
        assert AuditEvent.objects.filter(action="commerce.order.oversold").count() >= 1

    # 운영자가 M9 도구로 전액 환불 → refunded. 환불 사건을 다시 전달해도 재고 그대로.
    refunded = full_refund(hanbit, late, "scenario-11-oversold")
    assert status_of(hanbit, second) == "refunded"
    assert stock_of(hanbit, pen) == 0
    with with_tenant(hanbit):
        done_event = emit(
            "payments.refund.completed",
            payload={
                "refund": refunded.pk,
                "payment": late.pk,
                "order_ref": late.order_ref,
                "amount": late.amount,
                "currency": late.currency,
            },
            event_id="scenario-11-refund-again",
        )
        on_refund_completed(done_event)
    assert status_of(hanbit, second) == "refunded"
    assert stock_of(hanbit, pen) == 0

    # 취소된 주문에 늦은 결제가 성공 → refund_required → 전액 환불 → refunded(재고 차감 없음).
    cancelled = checkout(buyer, book, 1)
    pending = prepare(buyer, hanbit, cancelled)
    assert send(buyer, f"{ORDERS}/{cancelled}/cancel").status_code == 200
    assert status_of(hanbit, cancelled) == "cancelled"
    before = stock_of(hanbit, book)
    belated = complete(hanbit, buyer, cancelled, pending)
    assert status_of(hanbit, cancelled) == "refund_required"
    assert stock_of(hanbit, book) == before
    full_refund(hanbit, belated, "scenario-11-late")
    assert status_of(hanbit, cancelled) == "refunded"
    assert stock_of(hanbit, book) == before

    # 판매 채널(fake)에 상품·재고 동기화 기록이 남는다.
    worker.run_once("w1")
    shops = [v for (tenant, _), v in fake_channel.SHOPS.items() if tenant == "hanbit"]
    assert shops
    assert shops[0].stock[book.pk] == stock_of(hanbit, book)
    assert shops[0].stock[pen.pk] == stock_of(hanbit, pen)
    assert User.objects.filter(username="teacher").exists()
