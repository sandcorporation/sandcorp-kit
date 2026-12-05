"""데모 시나리오 — 판매 채널 동기화.

원장(`director`, 역할 admin)이 볼펜 재고를 조정하면 같은 트랜잭션에 채널 작업이 쌓이고, 워커가
fake 채널에 그때의 최신 재고를 보낸다. 채널이 죽어 있어도 강사(`teacher`, 역할 staff)의 주문·결제는
막히지 않으며, 채널이 살아난 뒤 워커가 최신 값으로 따라잡는다. 상품 다시 보내기는 운영 명령(시스템
주체)만 한다.
"""

from __future__ import annotations

import copy
from collections.abc import Iterator
from contextlib import contextmanager
from io import StringIO
from typing import Any

import pytest
from django.conf import settings
from django.contrib.auth.models import User
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import Client, override_settings

from sandcorp_kit.commerce import channel, fake_channel
from sandcorp_kit.commerce.fake_channel import Shop
from sandcorp_kit.commerce.models import ChannelSync, Order, Sku
from sandcorp_kit.commerce.service import create_order
from sandcorp_kit.core import worker
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import NotPermitted, Transient
from sandcorp_kit.core.models import Outbox, Tenant
from sandcorp_kit.payments import fake
from tests.lean_seed import lean_demo_seed
from tests.payments_helpers import principal
from tests.shared_rows import shared_fixture

pytestmark = pytest.mark.django_db

HANBIT = {"X-Tenant": "hanbit"}
PW = "pw-for-test"


def _conf() -> dict[str, Any]:
    conf: dict[str, Any] = dict(copy.deepcopy(settings.SANDCORP_KIT))
    conf["SLOTS"] = {**conf.get("SLOTS", {}), "commerce.channel": {"market": "fake"}}
    return conf


_pushed: dict[str, Any] = {}  # 시드 작업을 비운 뒤 채널이 가진 값 — 시험마다 이 상태에서 시작한다


def _build() -> Tenant:
    fake.PG.reset()
    fake_channel.reset()
    with override_settings(SANDCORP_KIT=_conf()):
        lean_demo_seed(PW)
        worker.run_once("w0")  # 시드가 쌓은 상품·재고 작업을 먼저 비운다
    _pushed["shops"] = copy.deepcopy(fake_channel.SHOPS)
    _pushed["journal"] = list(fake_channel.JOURNAL)
    return Tenant.objects.get(slug="hanbit")


@contextmanager
def _enter(tenant: Tenant) -> Iterator[Tenant]:
    fake.PG.reset()
    fake_channel.reset()
    if _pushed:
        fake_channel.SHOPS.update(copy.deepcopy(_pushed["shops"]))
        fake_channel.JOURNAL.extend(_pushed["journal"])
    with override_settings(SANDCORP_KIT=_conf()):
        yield tenant
    fake.PG.reset()
    fake_channel.reset()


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


def shop() -> Shop:
    found = [value for (tenant, _), value in fake_channel.SHOPS.items() if tenant == "hanbit"]
    return found[0] if found else Shop()


def due() -> None:
    Outbox.objects.update(due_at=now())


def paid_order(hanbit: Tenant, sku: Sku, quantity: int) -> tuple[Client, Any]:
    teacher_id = str(User.objects.get(username="teacher").pk)
    staff = principal(hanbit, "commerce.order", user=teacher_id)
    with with_tenant(hanbit):
        order = create_order(staff, [{"sku": sku.pk, "quantity": quantity}])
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
    return teacher, order


def test_director_adjusts_over_http_and_the_channel_gets_the_latest(hanbit: Tenant) -> None:
    sku = pen(hanbit)
    director = login("director")

    for delta in (-7, 3):
        made = send(
            director,
            f"/kit/commerce/skus/{sku.pk}/stock",
            {"delta": delta, "reason": "조정", "dedupe_key": f"channel-{delta}"},
        )
        assert made.status_code == 201, made.content
    assert shop().stock[sku.pk] == 100  # 채널 호출은 워커가 한다 — 아직 처음 값이다

    worker.run_once("w1")
    assert stock_of(hanbit, sku) == 96
    assert shop().stock[sku.pk] == 96
    assert shop().revision[sku.pk] == 2

    status = StringIO()
    call_command("kit_commerce", "channel", "status", "--tenant", "hanbit", stdout=status)
    assert "channels market" in status.getvalue()
    assert f"market stock {sku.pk} rev=2 stock=96" in status.getvalue()


def test_a_dead_channel_does_not_block_the_order_and_catches_up_later(hanbit: Tenant) -> None:
    sku = pen(hanbit)
    fake_channel.FAULTS.fail.extend([Transient("채널 점검 중")] * 3)

    _, order = paid_order(hanbit, sku, 3)
    worker.run_once("w1")  # 결제 사건과 채널 작업이 함께 돈다 — 채널은 실패한다

    with with_tenant(hanbit):
        assert Order.objects.get(pk=order.pk).status == "paid"
    assert stock_of(hanbit, sku) == 97
    assert shop().stock[sku.pk] == 100  # 채널은 아직 옛 값이다

    fake_channel.FAULTS.fail.clear()
    due()
    worker.run_once("w1")
    assert shop().stock[sku.pk] == 97
    with with_tenant(hanbit):
        done = ChannelSync.objects.get(subject_type=channel.KIND_STOCK, subject_id=sku.pk)
        assert (done.revision, done.stock) == (1, 97)


def test_command_resends_a_product_and_rejects_the_unknown(hanbit: Tenant) -> None:
    sku = pen(hanbit)
    base = ["kit_commerce", "channel"]

    out = StringIO()
    call_command(*base, "resync", "--tenant", "hanbit", "--product", sku.product_id, stdout=out)
    assert f"{sku.product_id} jobs=1" in out.getvalue()
    worker.run_once("w1")
    assert shop().products[sku.product_id].name == "볼펜"
    assert shop().stock[sku.pk] == 100
    assert all(not hasattr(s, "cost") for s in shop().products[sku.product_id].skus)

    forced = StringIO()
    call_command(
        *base, "resync", "--tenant", "hanbit", "--product", sku.product_id, "--force", stdout=forced
    )
    assert "jobs=1" in forced.getvalue()

    with pytest.raises(CommandError, match="not_found"):
        call_command(*base, "resync", "--tenant", "hanbit", "--product", "none")
    with pytest.raises(CommandError, match="--product"):
        call_command(*base, "resync", "--tenant", "hanbit")
    with pytest.raises(CommandError):
        call_command(*base, "status")


def test_teacher_cannot_resend_a_product(hanbit: Tenant) -> None:
    sku = pen(hanbit)
    teacher_id = str(User.objects.get(username="teacher").pk)
    staff = principal(hanbit, "commerce.order", user=teacher_id)
    with with_tenant(hanbit), pytest.raises(NotPermitted):
        channel.resync(staff, sku.product_id)
    assert not Outbox.objects.filter(status="pending").exists()
