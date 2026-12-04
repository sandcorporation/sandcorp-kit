"""데모 시나리오 — 장바구니에 담아 주문하기.

강사(`teacher`, 역할 staff)가 볼펜을 담고 수량을 바꾼 뒤 주문하면
장바구니가 비고 주문이 대기 상태로 생긴다.
재고가 모자라 주문이 거부되면 장바구니는 그대로 남는다. 다른 사용자의 장바구니에는 닿지 않는다.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest
from django.core.management import call_command
from django.test import Client

from sandcorp_kit.commerce.models import Order, Sku
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.payments import fake
from tests.shared_rows import shared_fixture

pytestmark = pytest.mark.django_db

HANBIT = {"X-Tenant": "hanbit"}
PW = "pw-for-test"
CART = "/kit/commerce/cart"


def _build() -> Tenant:
    call_command("demo_seed", password=PW)
    return Tenant.objects.get(slug="hanbit")


@contextmanager
def _enter(tenant: Tenant) -> Iterator[Tenant]:
    fake.PG.reset()
    yield tenant
    fake.PG.reset()


hanbit = shared_fixture(_build, _enter, name="hanbit")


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


def call(client: Client, method: str, path: str, data: object = None) -> Any:
    token = client.cookies["csrftoken"].value
    fn: Any = getattr(client, method)
    if method == "get":
        return fn(path, headers=HANBIT)
    return fn(
        path,
        data=data or {},
        content_type="application/json",
        headers=HANBIT | {"X-CSRFToken": token},
    )


def pen(hanbit: Tenant) -> Sku:
    with with_tenant(hanbit):
        return Sku.objects.get(product__name="볼펜")


def test_add_change_checkout_empties_the_cart(hanbit: Tenant) -> None:
    sku = pen(hanbit)
    teacher = login("teacher")

    added = call(teacher, "post", f"{CART}/items", {"sku": sku.pk, "quantity": 2})
    assert added.status_code == 201, added.content
    changed = call(teacher, "post", f"{CART}/items/{sku.pk}", {"quantity": 3})
    assert changed.status_code == 200
    assert [(line["sku"], line["quantity"]) for line in changed.json()["lines"]] == [(sku.pk, 3)]

    done = call(teacher, "post", f"{CART}/checkout")
    assert done.status_code == 201, done.content
    assert done.json()["status"] == "pending_payment"
    assert done.json()["total"] == 3 * sku.price
    assert call(teacher, "get", CART).json() == {"lines": [], "total": 0}
    with with_tenant(hanbit):
        assert Order.objects.filter(pk=done.json()["id"]).exists()
        assert Sku.objects.get(pk=sku.pk).stock == 100  # 결제 전에는 재고를 잡지 않는다


def test_refused_checkout_leaves_the_cart(hanbit: Tenant) -> None:
    sku = pen(hanbit)
    teacher = login("teacher")
    call(teacher, "post", f"{CART}/items", {"sku": sku.pk, "quantity": 5})
    with with_tenant(hanbit):
        Sku.objects.filter(pk=sku.pk).update(stock=2)

    short = call(teacher, "post", f"{CART}/checkout")
    assert short.status_code == 400
    assert short.json()["fields"] == {"lines.0.quantity": ["out_of_stock"]}
    assert [line["quantity"] for line in call(teacher, "get", CART).json()["lines"]] == [5]
    with with_tenant(hanbit):
        assert Order.objects.count() == 0


def test_carts_are_per_user_and_login_is_required(hanbit: Tenant) -> None:
    sku = pen(hanbit)
    teacher, director = login("teacher"), login("director")
    call(teacher, "post", f"{CART}/items", {"sku": sku.pk, "quantity": 1})

    assert call(director, "get", CART).json()["lines"] == []
    assert call(director, "delete", f"{CART}/items/{sku.pk}").status_code == 404
    empty = call(director, "post", f"{CART}/checkout")
    assert (empty.status_code, empty.json()["fields"]) == (400, {"lines": ["empty_cart"]})
    assert len(call(teacher, "get", CART).json()["lines"]) == 1

    assert Client().get(CART, headers=HANBIT).status_code == 401
    bad = call(teacher, "post", f"{CART}/items", {"sku": sku.pk, "quantity": 0})
    assert (bad.status_code, bad.json()["fields"]) == (400, {"quantity": ["invalid_quantity"]})
