"""데모 시나리오 — 주문 취소·이행·조회.

강사(주문자)는 결제 대기 주문을 취소하고 내 주문만 본다. 원장(`commerce.*`)은 테넌트 전체 주문을
보고 결제된 주문을 이행한다. 이행한 주문의 환불은 PG 호출 전에 막히고, 환불이 걸린 주문은 이행되지
않는다. 남의 주문·다른 테넌트의 주문은 없는 것처럼 404 다.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest
from booking.management.commands.demo_seed import seed
from django.contrib.auth.models import User
from django.core.management import call_command
from django.test import Client

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.commerce.models import Order, Sku
from sandcorp_kit.commerce.service import create_order
from sandcorp_kit.core import worker
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import Conflict
from sandcorp_kit.core.events import emit
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.payments import fake, service
from sandcorp_kit.payments.models import Payment, Refund
from tests.payments_helpers import principal
from tests.shared_rows import shared_fixture

pytestmark = pytest.mark.django_db

PW = "pw-for-test"
HANBIT = {"X-Tenant": "hanbit"}
ORDERS = "/kit/commerce/orders"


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


def pen(tenant: Tenant) -> Sku:
    with with_tenant(tenant):
        return Sku.objects.get(product__name="볼펜")


def order_by(tenant: Tenant, username: str) -> Order:
    user_id = str(User.objects.get(username=username).pk)
    who = principal(tenant, "commerce.order", user=user_id)
    with with_tenant(tenant):
        return create_order(who, [{"sku": pen(tenant).pk, "quantity": 1}])


def status_of(tenant: Tenant, order: Order) -> str:
    with with_tenant(tenant):
        return str(Order.objects.get(pk=order.pk).status)


def pay(hanbit: Tenant, order: Order) -> Payment:
    """주문자가 HTTP 로 결제를 시작·확정하고, 결제 승인 사건이 배달된다."""
    buyer = login("teacher")
    made = send(
        buyer,
        "/kit/payments/prepare",
        {"order_ref": f"ord:{order.pk}", "gateway": "toss", "amount": order.total},
    )
    assert made.status_code == 201, made.content
    payment_id = made.json()["payment"]["id"]
    done = send(
        buyer,
        f"/kit/payments/payments/{payment_id}/complete",
        {"paymentKey": f"pk-{order.pk}", "orderId": payment_id, "amount": str(order.total)},
    )
    assert done.status_code == 200, done.content
    worker.run_once("w1")
    with with_tenant(hanbit):
        return Payment.objects.get(pk=payment_id)


@pytest.fixture
def emitted(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    seen: list[str] = []

    def spy(name: str, **kwargs: Any) -> object:
        seen.append(name)
        return emit(name, **kwargs)

    monkeypatch.setattr("sandcorp_kit.commerce.service.emit", spy)
    return seen


def test_buyer_cancels_a_pending_order_and_a_manager_cancels_anyones(
    hanbit: Tenant, emitted: list[str]
) -> None:
    mine = order_by(hanbit, "teacher")
    theirs = order_by(hanbit, "director")
    teacher, director = login("teacher"), login("director")

    done = send(teacher, f"{ORDERS}/{mine.pk}/cancel")
    assert (done.status_code, done.json()["status"]) == (200, "cancelled")
    assert status_of(hanbit, mine) == "cancelled"

    gone = send(teacher, f"{ORDERS}/{theirs.pk}/cancel")  # 남의 주문은 있는지도 알리지 않는다
    assert gone.status_code == 404
    assert status_of(hanbit, theirs) == "pending_payment"

    by_manager = send(director, f"{ORDERS}/{theirs.pk}/cancel")
    assert (by_manager.status_code, by_manager.json()["status"]) == (200, "cancelled")
    with with_tenant(hanbit):
        assert AuditEvent.objects.filter(action="commerce.order.cancelled").count() == 2
    assert emitted.count("commerce.order.cancelled") == 2


def test_a_paid_order_cannot_be_cancelled_and_only_the_manager_fulfils_it(
    hanbit: Tenant, emitted: list[str]
) -> None:
    order = order_by(hanbit, "teacher")
    pay(hanbit, order)
    teacher, director = login("teacher"), login("director")

    assert send(teacher, f"{ORDERS}/{order.pk}/cancel").status_code == 409
    assert send(teacher, f"{ORDERS}/{order.pk}/fulfill").status_code == 403
    assert status_of(hanbit, order) == "paid"

    done = send(director, f"{ORDERS}/{order.pk}/fulfill")
    assert (done.status_code, done.json()["status"]) == (200, "fulfilled")
    assert send(director, f"{ORDERS}/{order.pk}/fulfill").status_code == 409  # 두 번은 안 된다
    assert emitted.count("commerce.order.fulfilled") == 1


def test_a_fulfilled_order_cannot_be_refunded_and_a_held_refund_blocks_fulfilment(
    hanbit: Tenant,
) -> None:
    fulfilled = order_by(hanbit, "teacher")
    held = order_by(hanbit, "teacher")
    first, second = pay(hanbit, fulfilled), pay(hanbit, held)
    director = login("director")
    operator = principal(hanbit, "payments.refund", "payments.read", user="operator")

    assert send(director, f"{ORDERS}/{fulfilled.pk}/fulfill").status_code == 200
    with with_tenant(hanbit), pytest.raises(Conflict):
        service.request_refund(
            operator, first.pk, amount=first.amount, reason="이행 뒤 환불", idempotency_key="a"
        )
    assert fake.PG.cancel_effects == 0  # PG 호출 전에 막혔다
    with with_tenant(hanbit):
        assert Refund.objects.count() == 0

    with with_tenant(hanbit):
        service.request_refund(
            operator, second.pk, amount=second.amount, reason="환불 먼저", idempotency_key="b"
        )
    blocked = send(director, f"{ORDERS}/{held.pk}/fulfill")
    assert blocked.status_code == 409
    assert status_of(hanbit, held) == "paid"  # 환불 완료 사건이 닫기 전까지 그대로
    with with_tenant(hanbit):
        assert Refund.objects.count() == 1


def test_lists_show_my_orders_to_a_buyer_and_everything_in_the_tenant_to_a_manager(
    hanbit: Tenant,
) -> None:
    mine = order_by(hanbit, "teacher")
    theirs = order_by(hanbit, "director")
    seoul = seed("seoul", "서울 학원", PW)
    elsewhere = order_by(seoul, "teacher")
    teacher, director = login("teacher"), login("director")

    own = read(teacher, ORDERS)
    assert own.status_code == 200
    assert [row["id"] for row in own.json()["items"]] == [mine.pk]
    everyone = read(director, ORDERS)
    assert {row["id"] for row in everyone.json()["items"]} == {mine.pk, theirs.pk}
    only_cancelled = read(director, f"{ORDERS}?filter[status]=cancelled")
    assert only_cancelled.json()["items"] == []

    assert read(teacher, f"{ORDERS}/{mine.pk}").status_code == 200
    assert read(teacher, f"{ORDERS}/{theirs.pk}").status_code == 404  # 남의 주문
    assert read(director, f"{ORDERS}/{elsewhere.pk}").status_code == 404  # 다른 테넌트
    assert send(director, f"{ORDERS}/{elsewhere.pk}/cancel").status_code == 404
    assert status_of(seoul, elsewhere) == "pending_payment"


def test_anonymous_and_viewer_are_turned_away(hanbit: Tenant) -> None:
    order = order_by(hanbit, "teacher")

    assert Client().get(ORDERS, headers=HANBIT).status_code == 401
    viewer = login("viewer")
    assert read(viewer, ORDERS).status_code == 403
    assert send(viewer, f"{ORDERS}/{order.pk}/cancel").status_code == 403
    assert send(viewer, f"{ORDERS}/{order.pk}/fulfill").status_code == 403
    assert status_of(hanbit, order) == "pending_payment"
