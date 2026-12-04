"""MySQL REPEATABLE READ 의 첫 스냅샷 — 바깥 트랜잭션이 취소·환불·조정 이전의 스냅샷을 쥔 채
구독자·재고 조정을 부른다. 일반 SELECT 는 옛 값을 보므로 잠금 읽기(또는 잠금 읽기로 얻은 행)를
써야 한다.
PostgreSQL(READ COMMITTED)에서는 어느 쪽이든 통과하고, MySQL 에서 옛 코드를 잡는다.
SQLite 는 행 잠금이 없어 건너뛴다.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator

import pytest
from django.db import connection, transaction

from sandcorp_kit.commerce import service, stock
from sandcorp_kit.commerce.models import Order, Product, Sku, StockMovement
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.payments.models import Payment, Refund
from tests.commerce.test_commerce_refund_hook import PG, close, completed_event, paid_order, request
from tests.commerce.test_commerce_stock import keeper
from tests.commerce.test_commerce_subscribers import actions, handle, paid_event
from tests.commerce_helpers import Store, open_store

pytestmark = pytest.mark.django_db(transaction=True)

WAIT = 10


@pytest.fixture
def store() -> Iterator[Store]:
    yield from open_store()


@pytest.fixture(autouse=True)
def _repeatable_read() -> Iterator[None]:
    """MySQL 은 이 시험 연결만 REPEATABLE READ 로 맞춘다 — 고객 DB 의 기본값이다(Django 는 READ
    COMMITTED 를 기본으로 건다). 다른 연결(스레드)은 Django 기본 그대로 커밋만 한다."""
    if connection.vendor == "sqlite":
        pytest.skip("SQLite 는 행 잠금이 없다 — PostgreSQL·MySQL 칸에서 돈다")
    if connection.vendor != "mysql":
        yield
        return
    with connection.cursor() as cursor:
        cursor.execute("SET SESSION transaction_isolation = 'REPEATABLE-READ'")
    try:
        yield
    finally:
        with connection.cursor() as cursor:
            cursor.execute("SET SESSION transaction_isolation = 'READ-COMMITTED'")


def other_connection[T](call: Callable[[], T]) -> T:
    """다른 연결(스레드)에서 `call` 을 끝까지 하고(커밋) 값을 돌려준다 — 예외는 다시 올린다."""
    out: list[T] = []
    errors: list[BaseException] = []

    def run() -> None:
        try:
            out.append(call())
        except BaseException as error:
            errors.append(error)
        finally:
            connection.close()

    thread = threading.Thread(target=run)
    thread.start()
    thread.join(WAIT)
    assert not thread.is_alive()
    if errors:
        raise errors[0]
    return out[0]


def take_snapshot(store: Store) -> None:
    """바깥 트랜잭션의 첫 일반 읽기 — MySQL 은 여기서 스냅샷이 정해진다."""
    with with_tenant(store.hanbit):
        Order.objects.count()
        Refund.objects.count()
        StockMovement.objects.count()


def test_a_late_payment_after_a_cancel_is_seen_through_an_old_snapshot(store: Store) -> None:
    order = store.order((store.pen, 2))
    payment = store.pay(order)
    envelope = paid_event(store, payment)

    with transaction.atomic():
        take_snapshot(store)  # 취소 전: 주문은 pending_payment
        cancelled = other_connection(
            lambda: _cancel(store, order)  # 다른 연결이 취소를 커밋한다
        )
        assert cancelled == "cancelled"
        handle(store, envelope)  # 결제 승인 구독자가 같은 트랜잭션 안에서 불린다

    after = store.reload(order)
    assert (after.status, after.payment_id) == ("refund_required", payment.pk)
    assert store.stock(store.pen) == 5
    assert "commerce.order.late_paid" in actions(order)  # NeedsHuman 이 아니라 운영 알림
    assert (
        StockMovement._base_manager.filter(  # check_tenancy: allow — 시험이 전체를 센다
            cause="sale"
        ).count()
        == 0
    )


def _cancel(store: Store, order: Order) -> str:
    with with_tenant(store.hanbit):
        return service.cancel(store.buyer(), order.pk).status


def test_a_refund_completed_after_the_snapshot_still_closes_the_order(store: Store) -> None:
    order, payment = paid_order(store)
    envelope = completed_event(store, payment.pk)

    with transaction.atomic():
        take_snapshot(store)  # 환불 전: 완료된 환불 행이 없다
        done = other_connection(lambda: request(store, payment))  # 다른 연결이 환불을 완료한다
        assert done.status == "completed"
        close(store, envelope)  # 환불 완료 구독자가 같은 트랜잭션 안에서 불린다

    assert store.reload(order).status == "refunded"
    assert PG.cancel_effects == 1
    assert "commerce.order.refunded" in actions(order)


def test_a_same_key_adjustment_race_returns_the_winner_inside_an_outer_transaction(
    store: Store,
) -> None:
    def adjust() -> StockMovement:
        with with_tenant(store.hanbit):
            return stock.adjust_stock(
                keeper(store.hanbit), store.pen.pk, 3, reason="입고", dedupe_key="snap"
            )

    with transaction.atomic():
        take_snapshot(store)  # 승자가 커밋하기 전의 스냅샷
        winner = other_connection(adjust)
        again = adjust()  # 일반 읽기는 승자를 못 보고 INSERT 가 유일 키에 막힌다

    assert again.pk == winner.pk
    assert store.stock(store.pen) == 8  # 한 번만 반영됐다
    with with_tenant(store.hanbit):
        assert StockMovement.objects.filter(dedupe_key="snap").count() == 1
        assert Sku.objects.get(pk=store.pen.pk).stock_revision >= 1


def test_an_order_made_after_the_snapshot_is_still_deducted(store: Store) -> None:
    with transaction.atomic():
        take_snapshot(store)  # 주문 전 — 주문 줄이 아직 없다

        def pay_new() -> tuple[Order, Payment]:
            made = store.order((store.pen, 2))
            return made, store.pay(made)

        order, payment = other_connection(pay_new)
        handle(store, paid_event(store, payment))

    assert store.reload(order).status == "paid"
    assert store.stock(store.pen) == 3  # 줄이 안 보여 차감이 빠지면 5 로 남는다


def test_a_sku_made_after_the_snapshot_is_out_of_stock_not_missing(store: Store) -> None:
    def make() -> str:
        with with_tenant(store.hanbit):
            product = Product.objects.create(name="새 상품", created_at=now())
            return Sku.objects.create(product=product, name="", price=100, stock=0).pk

    with transaction.atomic():
        take_snapshot(store)
        sku_id = other_connection(make)
        with with_tenant(store.hanbit), pytest.raises(stock.OutOfStock):
            stock.apply_delta(sku_id, -1)
