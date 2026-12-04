"""재고 동시성 — 두 연결(PostgreSQL·MySQL). SQLite 는 행 잠금이 없어 건너뛴다.

마지막 한 개를 두고 다투면 조건부 UPDATE 가 한 쪽만 통과시키고, SKU 를 서로 반대 순서로 잠그면
DB 가 교착을 보고하며 — 이 교착은 재고 부족과 다른 오류라 트랜잭션 통째로 다시 시도해 둘 다 끝난다.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator

import pytest
from django.db import OperationalError, connection, transaction

from sandcorp_kit.commerce import stock
from sandcorp_kit.commerce.models import Order, Sku, StockMovement
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import Rejected, Transient
from tests.commerce.test_commerce_stock import keeper
from tests.commerce.test_commerce_subscribers import handle, paid_event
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


def run_together(calls: list[Callable[[], object]]) -> list[object]:
    """호출을 한꺼번에 시작하고 결과(값 또는 예외)를 순서대로 돌려준다."""
    gate = threading.Barrier(len(calls))
    out: list[object] = [None] * len(calls)

    def runner(index: int, call: Callable[[], object]) -> None:
        try:
            gate.wait(WAIT)
            out[index] = call()
        except Exception as error:  # 결과로 돌려준다
            out[index] = error
        finally:
            connection.close()

    threads = [threading.Thread(target=runner, args=(i, c)) for i, c in enumerate(calls)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(WAIT)
        assert not thread.is_alive()
    return out


def last_unit_orders(store: Store) -> tuple[Order, Order]:
    """공책 재고를 1 로 두고 주문 둘(각 1개)을 결제 승인까지 만든다."""
    first = store.order((store.note, 1))
    second = store.order((store.note, 1), who=store.buyer("u2"))
    with with_tenant(store.hanbit):
        Sku.objects.filter(pk=store.note.pk).update(stock=1)
    store.pay(first)
    store.pay(second, store.buyer("u2"))
    return first, second


def deliver_to(store: Store, order: Order) -> Callable[[], object]:
    from sandcorp_kit.payments.models import Payment

    with with_tenant(store.hanbit):
        row = Payment.objects.get(order_ref=f"ord:{order.pk}")
    envelope = paid_event(store, row)

    def call() -> object:
        with transaction.atomic():  # 배달기가 구독자를 트랜잭션 안에서 부른다
            handle(store, envelope)
        return None

    return call


def test_two_orders_race_for_the_last_unit_and_only_one_deducts(store: Store) -> None:
    first, second = last_unit_orders(store)

    results = run_together([deliver_to(store, first), deliver_to(store, second)])

    assert results == [None, None]  # 재고 부족은 오류가 아니라 환불 대기로 옮긴다
    states = sorted([store.reload(first).status, store.reload(second).status])
    assert states == ["paid", "refund_required"]
    assert store.stock(store.note) == 0
    with with_tenant(store.hanbit):
        sold = list(StockMovement.objects.filter(cause="sale"))
    assert [(m.delta, m.sku_id) for m in sold] == [(-1, store.note.pk)]


def test_an_adjustment_and_a_sale_race_for_the_last_unit(store: Store) -> None:
    first = store.order((store.note, 1))
    with with_tenant(store.hanbit):
        Sku.objects.filter(pk=store.note.pk).update(stock=1)
    store.pay(first)
    sale = deliver_to(store, first)

    def adjust() -> object:
        with with_tenant(store.hanbit):
            return stock.adjust_stock(
                keeper(store.hanbit), store.note.pk, -1, reason="파손", dedupe_key="race-adjust"
            )

    results = run_together([sale, adjust])

    sold = store.reload(first).status == "paid"
    if sold:
        assert results[0] is None
        assert isinstance(results[1], Rejected)
        assert results[1].fields == {"delta": ["out_of_stock"]}
    else:
        assert store.reload(first).status == "refund_required"
        assert isinstance(results[1], StockMovement)
    assert store.stock(store.note) == 0
    with with_tenant(store.hanbit):
        assert StockMovement.objects.count() == 1


def test_the_same_adjustment_key_in_two_connections_applies_once(store: Store) -> None:
    def adjust() -> object:
        with with_tenant(store.hanbit):
            return stock.adjust_stock(
                keeper(store.hanbit), store.pen.pk, 3, reason="입고", dedupe_key="twice"
            )

    results = run_together([adjust, adjust])

    rows = [r for r in results if isinstance(r, StockMovement)]
    assert len(rows) == 2
    assert rows[0].pk == rows[1].pk
    assert store.stock(store.pen) == 8
    with with_tenant(store.hanbit):
        assert StockMovement.objects.count() == 1


def opposite_order(
    store: Store, attempts: int
) -> tuple[list[object], list[int], list[OperationalError]]:
    """두 트랜잭션이 SKU 둘을 서로 반대 순서로 잠근다 — 첫 시도에서만 둘이 첫 잠금을 쥔 채 만나
    (장벽) 반드시 교착이 난다. 결과·시도 횟수·DB 가 올린 오류를 돌려준다."""
    meet = threading.Barrier(2)
    attempted: list[int] = []
    db_errors: list[OperationalError] = []
    ids = (store.pen.pk, store.note.pk)

    def deduct_in(order: tuple[str, str]) -> Callable[[], object]:
        tries = {"n": 0}

        def work() -> None:
            tries["n"] += 1
            attempted.append(tries["n"])
            try:
                with with_tenant(store.hanbit), transaction.atomic():
                    stock.apply_delta(order[0], -1)
                    if tries["n"] == 1:
                        meet.wait(WAIT)  # 둘 다 첫 줄을 잠근 뒤에 둘째 줄로 간다
                    stock.apply_delta(order[1], -1)
            except OperationalError as error:
                db_errors.append(error)
                raise

        def call() -> object:
            return stock.retrying(work, attempts=attempts)

        return call

    results = run_together([deduct_in(ids), deduct_in((ids[1], ids[0]))])
    return results, attempted, db_errors


def test_a_real_deadlock_is_retried_until_both_finish(store: Store) -> None:
    results, attempted, db_errors = opposite_order(store, attempts=3)

    assert results == [None, None]
    assert len(attempted) == 3  # 교착의 희생자 한 쪽만 한 번 더 시도했다
    assert len(db_errors) == 1
    assert stock.is_lock_conflict(db_errors[0])  # 재고 부족(0행)이 아니라 DB 의 교착 보고
    assert (store.stock(store.pen), store.stock(store.note)) == (3, 0)  # 둘 다 한 개씩 빼 갔다


def test_a_deadlock_without_retries_left_is_transient_not_out_of_stock(store: Store) -> None:
    results, _, db_errors = opposite_order(store, attempts=1)

    transient = [r for r in results if isinstance(r, Transient)]
    assert len(transient) == 1
    assert results.count(None) == 1
    assert not any(isinstance(r, stock.OutOfStock) for r in results)
    assert stock.is_lock_conflict(db_errors[0])
    assert (store.stock(store.pen), store.stock(store.note)) == (4, 1)


def test_running_out_of_stock_is_not_retried_in_a_real_database(store: Store) -> None:
    tries: list[int] = []

    def work() -> None:
        tries.append(1)
        with with_tenant(store.hanbit), transaction.atomic():
            stock.apply_delta(store.note.pk, -3)

    with pytest.raises(stock.OutOfStock):
        stock.retrying(work)

    assert len(tries) == 1
    assert store.stock(store.note) == 2
