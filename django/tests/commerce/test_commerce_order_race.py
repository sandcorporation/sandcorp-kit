"""주문 취소·이행 경합 — 두 연결(PostgreSQL·MySQL). SQLite 는 행 잠금이 없어 건너뛴다.

잠금 순서는 훅·결제 구독자·환불 구독자가 결제 → 주문, `fulfill`·`cancel` 이 주문 → 환불 행
(잠금 읽기)이고 어느 쪽도 거꾸로 가지 않는다. 먼저 잠근 쪽이 트랜잭션을 쥐고 있는 동안 다른 쪽을
시작하고(`sleep` 없이 이벤트로), 풀어 주면 뒤쪽이 앞쪽의 결과를 보고 판단한다. 순서를 정하지 않은
경합은 어느 쪽이 먼저든 같은 불변식을 만족하는지 본다.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator

import pytest
from django.db import connection, transaction

from sandcorp_kit.commerce import service
from sandcorp_kit.commerce.models import Order, StockMovement
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import Conflict
from sandcorp_kit.core.transitions import IllegalTransition
from sandcorp_kit.payments.models import Payment
from tests.commerce.test_commerce_refund_hook import PG, paid_order, refund_rows, request
from tests.commerce.test_commerce_stock_race import deliver_to, run_together
from tests.commerce.test_commerce_subscribers import actions, handle, paid_event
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


class Holder:
    """호출을 트랜잭션 안에서 하고 `release` 가 올 때까지 커밋하지 않는다 — 그동안 잠금을 쥔다."""

    def __init__(self, call: Callable[[], object]) -> None:
        self.held = threading.Event()
        self.release = threading.Event()
        self.result: object = None
        self._call = call
        self._thread = threading.Thread(target=self._run)

    def _run(self) -> None:
        try:
            with transaction.atomic():
                self.result = self._call()
                self.held.set()
                self.release.wait(WAIT)
        except Exception as error:
            self.result = error
        finally:
            self.held.set()
            connection.close()

    def __enter__(self) -> Holder:
        self._thread.start()
        assert self.held.wait(WAIT)
        return self

    def __exit__(self, *exc: object) -> None:
        self.release.set()
        self._thread.join(WAIT)
        assert not self._thread.is_alive()


class Follower:
    """다른 연결에서 호출 하나를 하고 결과(값 또는 예외)를 남긴다. `started` 는 호출 직전에 선다."""

    def __init__(self, call: Callable[[], object]) -> None:
        self.started = threading.Event()
        self.result: object = None
        self._call = call
        self._thread = threading.Thread(target=self._run)

    def _run(self) -> None:
        try:
            self.started.set()
            self.result = self._call()
        except Exception as error:
            self.result = error
        finally:
            connection.close()

    def begin(self) -> None:
        self._thread.start()
        assert self.started.wait(WAIT)

    def finish(self) -> object:
        self._thread.join(WAIT)
        assert not self._thread.is_alive()
        return self.result


def race(first: Callable[[], object], second: Callable[[], object]) -> tuple[object, object]:
    """`first` 가 잠금을 쥔 채로 `second` 를 시작하고, `second` 가 떠난 뒤에 `first` 를 커밋한다."""
    follower = Follower(second)
    with Holder(first) as holder:
        follower.begin()
        holder.release.set()
    return holder.result, follower.finish()


def cancel_of(store: Store, order: Order) -> Callable[[], object]:
    def call() -> object:
        with with_tenant(store.hanbit):
            return service.cancel(store.buyer(), order.pk)

    return call


def fulfill_of(store: Store, order: Order) -> Callable[[], object]:
    def call() -> object:
        with with_tenant(store.hanbit):
            return service.fulfill(store.manager(), order.pk)

    return call


def refund_of(store: Store, payment: Payment, key: str = "race") -> Callable[[], object]:
    def call() -> object:
        return request(store, payment, key=key)

    return call


def sales() -> int:
    return StockMovement._base_manager.filter(  # check_tenancy: allow — 시험이 전체를 센다
        cause="sale"
    ).count()


# ── 결제 승인 × 취소 ─────────────────────────────────────────────────────


def test_payment_settles_first_so_the_cancel_is_rejected(store: Store) -> None:
    order = store.order((store.pen, 2))
    store.pay(order)

    _, cancelled = race(deliver_to(store, order), cancel_of(store, order))

    assert isinstance(cancelled, IllegalTransition)
    after = store.reload(order)
    assert after.status == "paid"
    assert store.stock(store.pen) == 3
    assert sales() == 1


def test_cancel_first_turns_the_late_payment_into_a_refund_required_order(store: Store) -> None:
    order = store.order((store.pen, 2))
    payment = store.pay(order)

    cancelled, delivered = race(cancel_of(store, order), deliver_to(store, order))

    assert getattr(cancelled, "status", None) == "cancelled"
    assert delivered is None  # 늦은 결제는 오류가 아니라 환불 대기로 옮긴다
    after = store.reload(order)
    assert (after.status, after.payment_id) == (
        "refund_required",
        payment.pk,
    )  # 결제를 삼키지 않는다
    assert store.stock(store.pen) == 5
    assert sales() == 0
    assert "commerce.order.late_paid" in actions(order)  # 운영 알림
    assert refund_rows() == 0

    done = request(store, payment)  # 운영자가 가짜 PG 로 환불한다
    assert done.status == "completed"
    store.deliver()
    assert store.reload(order).status == "refunded"
    assert PG.cancel_effects == 1


def test_payment_and_cancel_started_together_end_in_a_consistent_state(store: Store) -> None:
    order = store.order((store.pen, 2))
    payment = store.pay(order)

    delivered, cancelled = run_together([deliver_to(store, order), cancel_of(store, order)])

    assert delivered is None
    after = store.reload(order)
    if isinstance(cancelled, Conflict):
        assert (after.status, store.stock(store.pen), sales()) == ("paid", 3, 1)
    else:
        assert (after.status, store.stock(store.pen), sales()) == ("refund_required", 5, 0)
    assert after.payment_id == payment.pk  # 어느 쪽이든 결제는 주문에 묶인다
    assert refund_rows() == 0


# ── 서로 다른 결제 둘이 같은 주문에 승인 ─────────────────────────────────


def test_two_payments_on_one_order_first_owns_it_and_second_only_alerts(store: Store) -> None:
    order = store.order((store.pen, 2))
    first = store.start(order)
    with with_tenant(store.hanbit):
        Payment.objects.filter(pk=first.pk).update(status="expired")
    second = store.start(order)  # 둘째 시도
    envelopes = [paid_event(store, first), paid_event(store, second)]

    def deliver(index: int) -> Callable[[], object]:
        def call() -> object:
            with transaction.atomic():
                handle(store, envelopes[index])
            return None

        return call

    results = run_together([deliver(0), deliver(1)])

    assert results == [None, None]
    after = store.reload(order)
    assert after.status == "paid"
    assert after.payment_id in {first.pk, second.pk}
    assert store.stock(store.pen) == 3  # 재고는 한 번만 줄었다
    assert sales() == 1
    assert actions(order).count("commerce.order.payment_conflict") == 1  # 진 쪽은 알림만
    assert actions(order).count("commerce.order.paid") == 1


# ── 이행 × 환불 요청 ─────────────────────────────────────────────────────


def test_fulfill_locks_first_so_the_refund_is_rejected_before_the_pg_call(store: Store) -> None:
    order, payment = paid_order(store)

    fulfilled, refused = race(fulfill_of(store, order), refund_of(store, payment))

    assert getattr(fulfilled, "status", None) == "fulfilled"
    assert isinstance(refused, IllegalTransition)  # 정책 훅이 PG 호출 전에 막는다
    assert refund_rows() == 0  # 예약도 PG 호출도 없다
    assert PG.cancel_effects == 0
    assert store.reload(order).status == "fulfilled"


def test_refund_reserved_first_so_the_fulfill_is_rejected(store: Store) -> None:
    order, payment = paid_order(store)

    refunded, refused = race(refund_of(store, payment), fulfill_of(store, order))

    assert getattr(refunded, "status", None) == "completed"
    assert isinstance(refused, Conflict)
    assert getattr(refused, "extra", {}).get("reason") == "refund_in_progress"
    assert refund_rows() == 1
    assert store.reload(order).status == "paid"  # 이행되지 않았다 — 환불 완료 사건이 닫는다


def test_fulfill_and_refund_started_together_never_both_succeed(store: Store) -> None:
    order, payment = paid_order(store)

    fulfilled, refunded = run_together([fulfill_of(store, order), refund_of(store, payment)])

    assert not (
        getattr(fulfilled, "status", None) == "fulfilled"
        and getattr(refunded, "status", None) == "completed"
    )
    if getattr(fulfilled, "status", None) == "fulfilled":
        assert refund_rows() == 0 and PG.cancel_effects == 0
    else:
        assert getattr(refunded, "status", None) == "completed"
        assert store.reload(order).status == "paid"
