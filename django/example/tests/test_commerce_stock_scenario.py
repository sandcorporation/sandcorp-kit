"""데모 시나리오 — 재고 조정과 변동 장부.

원장(`director`, 역할 admin)이 볼펜 재고를 HTTP·관리 명령으로 조정하고,
강사(`teacher`, 역할 staff)는 조정할 수 없다. 팔 수 있는 수보다 많이 결제된 주문은 환불 대기로 가고,
환불이 끝난 뒤의 재고 복구는 자동이 아니라 운영자의 `restock` 조정이다.
조정 내역은 변동 장부 목록에 남는다.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from io import StringIO
from typing import Any

import pytest
from django.contrib.auth.models import User
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import Client

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.commerce import stock
from sandcorp_kit.commerce.models import Order, Sku, StockMovement
from sandcorp_kit.commerce.service import create_order
from sandcorp_kit.core import worker
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import NotPermitted
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.payments import fake
from tests.lean_seed import lean_demo_seed
from tests.payments_helpers import principal
from tests.shared_rows import shared_fixture

pytestmark = pytest.mark.django_db

HANBIT = {"X-Tenant": "hanbit"}
PW = "pw-for-test"


def _build() -> Tenant:
    lean_demo_seed(PW)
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


def test_director_adjusts_over_http_and_it_shows_in_the_list(hanbit: Tenant) -> None:
    sku = pen(hanbit)
    director = login("director")

    made = send(
        director,
        f"/kit/commerce/skus/{sku.pk}/stock",
        {"delta": -7, "reason": "파손 폐기", "dedupe_key": "scenario-1"},
    )
    assert made.status_code == 201, made.content
    assert (made.json()["cause"], made.json()["delta"], made.json()["reason"]) == (
        "adjust",
        -7,
        "파손 폐기",
    )
    assert stock_of(hanbit, sku) == 93

    again = send(
        director,
        f"/kit/commerce/skus/{sku.pk}/stock",
        {"delta": -7, "reason": "파손 폐기", "dedupe_key": "scenario-1"},
    )
    assert again.status_code == 201
    assert again.json()["id"] == made.json()["id"]  # 같은 키는 한 번만 반영된다
    assert stock_of(hanbit, sku) == 93

    listed = director.get(f"/kit/commerce/stock-movements?filter[sku]={sku.pk}", headers=HANBIT)
    assert listed.status_code == 200
    [row] = listed.json()["items"]
    assert (row["cause"], row["delta"], row["reason"]) == ("adjust", -7, "파손 폐기")
    with with_tenant(hanbit):
        assert AuditEvent.objects.filter(action="commerce.stock.adjust").count() == 1


def test_teacher_cannot_adjust_or_read_the_ledger(hanbit: Tenant) -> None:
    sku = pen(hanbit)
    teacher = login("teacher")  # 역할 staff — commerce.stock 이 없다

    refused = send(teacher, f"/kit/commerce/skus/{sku.pk}/stock", {"delta": 5, "reason": "x"})
    assert refused.status_code == 403
    assert teacher.get("/kit/commerce/stock-movements", headers=HANBIT).status_code == 403
    assert stock_of(hanbit, sku) == 100
    with with_tenant(hanbit):
        assert StockMovement.objects.count() == 0


def test_http_rejections_name_the_field(hanbit: Tenant) -> None:
    sku = pen(hanbit)
    director = login("director")
    path = f"/kit/commerce/skus/{sku.pk}/stock"

    short = send(director, path, {"delta": -101, "reason": "과다"})
    assert (short.status_code, short.json()["fields"]) == (400, {"delta": ["out_of_stock"]})
    zero = send(director, path, {"delta": 0, "reason": "없음"})
    assert zero.json()["fields"] == {"delta": ["invalid_delta"]}
    blank = send(director, path, {"delta": 1, "reason": " "})
    assert blank.json()["fields"] == {"reason": ["required"]}
    assert stock_of(hanbit, sku) == 100


def test_command_adjusts_and_lists(hanbit: Tenant) -> None:
    sku = pen(hanbit)
    base = ["kit_commerce", "stock"]
    out = StringIO()
    call_command(
        *base, "adjust", "--tenant", "hanbit", "--sku", sku.pk,
        "--delta", "12", "--reason", "입고", stdout=out,
    )  # fmt: skip
    assert "+12" in out.getvalue()
    assert stock_of(hanbit, sku) == 112

    listing = StringIO()
    call_command(*base, "list", "--tenant", "hanbit", "--sku", sku.pk, stdout=listing)
    assert "adjust +12 입고" in listing.getvalue()

    with pytest.raises(CommandError, match="out_of_stock"):
        call_command(
            *base, "adjust", "--tenant", "hanbit", "--sku", sku.pk,
            "--delta", "-500", "--reason", "과다",
        )  # fmt: skip
    assert stock_of(hanbit, sku) == 112


def test_command_needs_a_tenant(hanbit: Tenant) -> None:
    with pytest.raises(CommandError):
        call_command("kit_commerce", "stock", "list")


def test_oversold_order_waits_for_refund_and_restock_is_the_operators(hanbit: Tenant) -> None:
    sku = pen(hanbit)
    teacher_id = str(User.objects.get(username="teacher").pk)
    staff = principal(hanbit, "commerce.order", user=teacher_id)
    with with_tenant(hanbit):
        order = create_order(staff, [{"sku": sku.pk, "quantity": 3}])
        Sku.objects.filter(pk=sku.pk).update(stock=1)  # 결제 사이에 다른 판매로 줄었다

    teacher = login("teacher")
    made = send(
        teacher,
        "/kit/payments/prepare",
        {"order_ref": f"ord:{order.pk}", "gateway": "toss", "amount": 1},
    )
    assert made.status_code == 201, made.content
    payment = made.json()["payment"]
    done = send(
        teacher,
        f"/kit/payments/payments/{payment['id']}/complete",
        {"paymentKey": "pk-1", "orderId": payment["id"], "amount": str(order.total)},
    )
    assert done.status_code == 200, done.content
    worker.run_once("w1")

    with with_tenant(hanbit):
        assert Order.objects.get(pk=order.pk).status == "refund_required"
        assert StockMovement.objects.count() == 0  # 차감도 복구도 자동으로 일어나지 않는다
    assert stock_of(hanbit, sku) == 1

    director = login("director")
    restocked = send(
        director,
        f"/kit/commerce/skus/{sku.pk}/stock",
        {"delta": 3, "reason": "주문 환불 뒤 재입고", "restock": True},
    )
    assert restocked.status_code == 201, restocked.content
    assert restocked.json()["cause"] == "restock"
    assert stock_of(hanbit, sku) == 4

    refused = send(
        director,
        f"/kit/commerce/skus/{sku.pk}/stock",
        {"delta": -1, "reason": "재입고 아님", "restock": True},
    )
    assert refused.json()["fields"] == {"delta": ["invalid_delta"]}
    with with_tenant(hanbit):
        assert AuditEvent.objects.filter(action="commerce.stock.restock").count() == 1


def test_service_refuses_a_principal_without_the_scope(hanbit: Tenant) -> None:
    sku = pen(hanbit)
    staff = principal(hanbit, "commerce.order", user="teacher")
    with with_tenant(hanbit), pytest.raises(NotPermitted):
        stock.adjust_stock(staff, sku.pk, 1, reason="권한 없음")
    boss = principal(hanbit, "commerce.stock", user="director")
    with with_tenant(hanbit):
        moved = stock.adjust_stock(boss, sku.pk, 1, reason="권한 있음")
    assert (moved.cause, moved.delta) == ("adjust", 1)
