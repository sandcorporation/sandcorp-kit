"""데모 시나리오 — 옵션 있는 교재와 옵션 없는 문구를 SKU 단위로 주문한다.

`demo_seed` 가 교재(학년·권 두 축, SKU 4개)와 볼펜(옵션 없음, SKU 하나)을 만든다.
직원은 SKU 로 주문하고, 보관된 상품·꺼진 SKU 는 거부된다.
원가(`cost`)는 `commerce.cost` 스코프가 있는 쪽에만 보인다.
"""

from __future__ import annotations

from typing import Any, cast

import pytest
from django.core.management import call_command
from django.test import Client

from sandcorp_kit.commerce import catalog
from sandcorp_kit.commerce.models import OptionAxis, OptionValue, Product, Sku, SkuValue
from sandcorp_kit.commerce.service import create_order
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import Rejected
from sandcorp_kit.core.models import Tenant
from tests.payments_helpers import principal
from tests.shared_rows import shared_fixture

pytestmark = pytest.mark.django_db

HANBIT = {"X-Tenant": "hanbit"}


def _build() -> Tenant:
    call_command("demo_seed", password="pw-for-test")
    return Tenant.objects.get(slug="hanbit")


hanbit = shared_fixture(_build, name="hanbit")


def _login(username: str) -> Client:
    client = Client(enforce_csrf_checks=True)
    client.get("/kit/auth/csrf/")
    token = client.cookies["csrftoken"].value
    done = client.post(
        "/kit/auth/login/",
        {"username": username, "password": "pw-for-test"},
        content_type="application/json",
        headers={"X-CSRFToken": token},
    )
    assert done.status_code == 200, done.content
    return client


def test_seed_makes_book_with_two_axes_and_pen_without_options(hanbit: Tenant) -> None:
    call_command("demo_seed", password="pw-for-test")  # 다시 돌려도 같다
    with with_tenant(hanbit):
        book = Product.objects.get(name="수학 교재")
        pen = Product.objects.get(name="볼펜")
        assert book.axes.count() == 2
        assert sorted(book.skus.values_list("name", flat=True)) == [
            "중1 / 상",
            "중1 / 하",
            "중2 / 상",
            "중2 / 하",
        ]
        assert [(s.combo_key, s.price) for s in pen.skus.all()] == [("", 1000)]
        assert Product.objects.count() == 2


def test_seed_adds_products_to_a_demo_database_that_already_has_courses(hanbit: Tenant) -> None:
    with with_tenant(hanbit):
        for model in (SkuValue, Sku, OptionValue, OptionAxis, Product):
            model.objects.all().delete()  # 수업은 있고 상품만 없는 기존 데모 DB
        assert Product.objects.count() == 0
    call_command("demo_seed", password="pw-for-test")
    call_command("demo_seed", password="pw-for-test")
    with with_tenant(hanbit):
        assert sorted(Product.objects.values_list("name", flat=True)) == ["볼펜", "수학 교재"]
        assert Sku.objects.count() == 5


def test_order_per_sku_then_archived_and_inactive_are_rejected(hanbit: Tenant) -> None:
    staff = principal(hanbit, "commerce.order", user="teacher")
    boss = principal(hanbit, "commerce.product", user="director")
    with with_tenant(hanbit):
        book = Product.objects.get(name="수학 교재")
        first = book.skus.get(name="중1 / 상")
        second = book.skus.get(name="중2 / 하")
        order = create_order(
            staff, [{"sku": first.pk, "quantity": 2}, {"sku": second.pk, "quantity": 1}]
        )
        assert order.total == 36000

        catalog.set_sku_active(boss, first.pk, False)
        with pytest.raises(Rejected) as off:
            create_order(staff, [{"sku": first.pk, "quantity": 1}])
        assert off.value.code == "sku_unavailable"

        catalog.archive_product(boss, book.pk)
        with pytest.raises(Rejected) as gone:
            create_order(staff, [{"sku": second.pk, "quantity": 1}])
        assert gone.value.code == "sku_unavailable"

        catalog.restore_product(boss, book.pk)
        assert create_order(staff, [{"sku": second.pk, "quantity": 1}]).total == 12000
        pen = Sku.objects.get(product__name="볼펜")
        assert create_order(staff, [{"sku": pen.pk, "quantity": 3}]).total == 3000


def test_cost_is_visible_only_with_cost_scope(hanbit: Tenant) -> None:
    director = _login("director")  # 역할 admin — commerce.* 를 가진다
    listed = director.get("/kit/commerce/products?sort=name", headers=HANBIT)
    assert listed.status_code == 200
    assert {row["name"]: row["cost"] for row in listed.json()["items"]} == {
        "볼펜": 300,
        "수학 교재": 7000,
    }


def test_a_buyer_role_reads_products_without_cost_and_cannot_change_them(hanbit: Tenant) -> None:
    """구매자(역할 staff — `commerce.order` 만)로 도는 시험. 브라우저 E2E 는 director(admin)로만
    돌아 구매자의 403 을 못 잡았다."""
    teacher = _login("teacher")
    listed = teacher.get("/kit/commerce/products?sort=name", headers=HANBIT)
    assert listed.status_code == 200
    items = listed.json()["items"]
    assert {row["name"] for row in items} == {"볼펜", "수학 교재"}
    assert all("cost" not in row for row in items)
    detail = teacher.get(f"/kit/commerce/products/{items[0]['id']}", headers=HANBIT)
    assert detail.status_code == 200
    assert "cost" not in detail.json()
    token = teacher.cookies["csrftoken"].value
    made = teacher.post(
        "/kit/commerce/products",
        {"name": "x", "price": 1},
        content_type="application/json",
        headers={**HANBIT, "X-CSRFToken": token},
    )
    assert made.status_code == 403


def test_cost_filter_is_refused_without_cost_scope(hanbit: Tenant) -> None:
    from sandcorp_kit.commerce.lists import PRODUCTS
    from sandcorp_kit.core.errors import InvalidFilter

    who = principal(hanbit, "commerce.product", user="director")
    with with_tenant(hanbit):
        page = cast("dict[str, Any]", PRODUCTS.run(who, {"sort": "name"}))
        assert all("cost" not in row for row in page["items"])
        with pytest.raises(InvalidFilter):
            PRODUCTS.run(who, {"sort": "cost"})
