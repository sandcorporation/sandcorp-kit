"""장바구니 담기와 결제 이동(checkout)이 겹칠 때 — 읽은 뒤에 담긴 줄이 같이 지워지지 않는다.
SQLite 는 행 잠금이 없어 건너뛴다(PostgreSQL·MySQL 칸에서 돈다)."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from typing import Any

import pytest
from django.db import connection

from sandcorp_kit.commerce import cart, service
from sandcorp_kit.commerce.models import Order
from sandcorp_kit.core.context import with_tenant
from tests.commerce_helpers import Store, open_store
from tests.state_backends import wait_blocked

pytestmark = pytest.mark.django_db(transaction=True)

WAIT = 10


@pytest.fixture
def store() -> Iterator[Store]:
    if connection.vendor == "sqlite":
        pytest.skip("SQLite 는 행 잠금이 없다")
    yield from open_store()


def test_a_line_added_while_checking_out_survives(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    who = store.buyer()
    with with_tenant(store.hanbit):
        cart.add_item(who, store.pen.pk, 1)

    read = threading.Event()  # 결제 이동이 줄을 읽고 주문을 만들었다
    release = threading.Event()
    real = service.create_order

    def create_then_wait(principal: Any, items: Any) -> Order:
        order = real(principal, items)
        read.set()
        assert release.wait(WAIT)
        return order

    monkeypatch.setattr("sandcorp_kit.commerce.cart.create_order", create_then_wait)
    errors: list[BaseException] = []
    orders: list[Order] = []

    def run(call: Any) -> None:
        try:
            with with_tenant(store.hanbit):
                call()
        except BaseException as error:
            errors.append(error)
        finally:
            connection.close()

    checkout = threading.Thread(target=run, args=(lambda: orders.append(cart.checkout(who)),))
    adding = threading.Thread(target=run, args=(lambda: cart.add_item(who, store.note.pk, 1),))
    checkout.start()
    assert read.wait(WAIT)
    adding.start()
    # 잠금이 있으면 담기가 서버의 잠금 대기로 보이고(사건), 없으면 바로 끝나
    # 줄이 지워질 자리에 들어간다
    wait_blocked(lambda: not adding.is_alive(), timeout=WAIT)
    release.set()
    checkout.join(WAIT)
    adding.join(WAIT)
    assert not checkout.is_alive()
    assert not adding.is_alive()
    assert not errors

    with with_tenant(store.hanbit):
        assert [line.sku_id for line in orders[0].lines.all()] == [store.pen.pk]
        assert cart.lines_of(who)[0].sku_id == store.note.pk  # 주문에 안 들어간 줄은 남는다
        assert len(cart.lines_of(who)) == 1
