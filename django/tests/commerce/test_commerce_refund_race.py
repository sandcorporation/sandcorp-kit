"""환불 정책 훅·초과 판매 롤백 — 두 연결(PostgreSQL·MySQL). SQLite 는 행 잠금이 없어 건너뛴다.

훅은 결제 행을 잠근 뒤 주문 행을 잠그고 트랜잭션이 끝날 때까지 쥔다(결제 → 주문). 같은 결제에 대한
환불 요청 둘은 결제 잠금에서 한 줄로 서고, 초과 판매의 세이브포인트 되돌림은 바깥 트랜잭션 안에서도
첫 SKU 차감을 함께 되돌린다.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator

import pytest
from django.db import OperationalError, connection, transaction

from sandcorp_kit.commerce.models import Order, Sku, StockMovement
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import Conflict
from sandcorp_kit.payments.models import Payment, Refund
from sandcorp_kit.payments.policy import check_refund
from sandcorp_kit.payments.service import request_refund
from tests.commerce.test_commerce_refund_hook import operator
from tests.commerce.test_commerce_stock_race import deliver_to, run_together
from tests.commerce_helpers import Store, open_store

pytestmark = pytest.mark.django_db(transaction=True)

WAIT = 10


@pytest.fixture
def store() -> Iterator[Store]:
    yield from open_store()


@pytest.fixture(autouse=True)
def _server_db() -> None:
    if connection.vendor == "sqlite":
        pytest.skip("SQLite 는 행 잠금이 없다 — PostgreSQL·MySQL 칸에서 돈다")


def paid(store: Store) -> tuple[Order, Payment]:
    order = store.order((store.pen, 2))
    payment = store.pay(order)
    store.deliver()
    assert store.reload(order).status == "paid"
    return order, payment


def order_is_locked(order: Order) -> bool:
    """다른 연결에서 주문 행을 기다리지 않고 잠가 본다 — 못 잠그면 누가 쥐고 있다."""
    try:
        with transaction.atomic():
            Order._base_manager.select_for_update(  # check_tenancy: allow — 잠금 탐침
                nowait=True
            ).get(pk=order.pk)
    except OperationalError:
        return True
    return False


def test_the_hook_holds_the_order_lock_until_the_transaction_ends(store: Store) -> None:
    order, payment = paid(store)
    inside = threading.Event()
    release = threading.Event()
    failures: list[BaseException] = []

    def hold() -> None:
        try:
            with with_tenant(store.hanbit), transaction.atomic():
                locked = Payment.objects.select_for_update().get(pk=payment.pk)  # 결제 → 주문
                check_refund(locked, locked.amount)
                inside.set()
                release.wait(WAIT)
        except BaseException as error:
            failures.append(error)
            inside.set()
        finally:
            connection.close()

    thread = threading.Thread(target=hold)
    thread.start()
    try:
        assert inside.wait(WAIT)
        assert order_is_locked(order)  # 훅이 끝나도 트랜잭션이 끝나기 전까지 쥔다
    finally:
        release.set()
        thread.join(WAIT)
    assert not thread.is_alive()
    assert failures == []
    assert not order_is_locked(order)


def test_two_refund_requests_on_one_payment_line_up_and_only_one_is_reserved(
    store: Store,
) -> None:
    _, payment = paid(store)

    def ask(key: str) -> Callable[[], object]:
        def call() -> object:
            with with_tenant(store.hanbit):
                return request_refund(
                    operator(store),
                    payment.pk,
                    amount=payment.amount,
                    reason="운영자 환불",
                    idempotency_key=key,
                )

        return call

    results = run_together([ask("race-1"), ask("race-2")])

    done = [r for r in results if isinstance(r, Refund)]
    refused = [r for r in results if isinstance(r, Conflict)]
    assert (len(done), len(refused)) == (1, 1)  # 가능액을 넘는 쪽은 PG 호출 없이 막힌다
    assert Refund._base_manager.count() == 1  # check_tenancy: allow — 시험이 전체를 센다


def test_oversold_rolls_back_to_the_savepoint_inside_an_outer_transaction(store: Store) -> None:
    first, second = sorted([store.pen, store.note], key=lambda sku: sku.pk)
    order = store.order((first, 1), (second, 1))
    store.pay(order)
    before = store.stock(first)
    with with_tenant(store.hanbit):
        Sku.objects.filter(pk=second.pk).update(stock=0)

    assert run_together([deliver_to(store, order)]) == [None]  # 오류가 아니라 환불 대기

    after = store.reload(order)
    assert after.status == "refund_required"
    assert store.stock(first) == before  # 첫 SKU 의 차감은 세이브포인트와 함께 사라졌다
    with with_tenant(store.hanbit):
        assert StockMovement.objects.filter(cause="sale").count() == 0
