"""환불 동시성 — 두 연결(PostgreSQL·MySQL). SQLite 는 행 잠금이 없어 건너뛴다.

같은 결제에 서로 다른 멱등 키로 전액 환불을 동시에 요청하면 결제 행 잠금이 가능액 계산을
직렬화한다 — 한 쪽만 예약되고 PG 취소는 한 번이다. 같은 키 동시 요청은 한 환불로 모인다.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from typing import Any

import pytest
from django.db import connection

from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.payments import fake, service
from sandcorp_kit.payments.errors import RefundNotAllowed
from sandcorp_kit.payments.models import Payment, Refund
from tests.payments_helpers import Shop, open_shop
from tests.state_backends import wait_blocked

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def shop() -> Iterator[Shop]:
    yield from open_shop()


WAIT = 10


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


def test_two_full_refunds_with_different_keys_reserve_once(shop: Shop) -> None:
    payment = shop.paid("o1")

    def ask(key: str) -> Callable[[], object]:
        def call() -> object:
            with with_tenant(shop.hanbit):
                return service.request_refund(
                    shop.admin(),
                    payment.pk,
                    amount=15000,
                    reason="동시",
                    idempotency_key=key,
                )

        return call

    results = run_together([ask("k1"), ask("k2")])
    refused = [r for r in results if isinstance(r, RefundNotAllowed)]
    done = [r for r in results if isinstance(r, Refund)]
    assert (len(done), len(refused)) == (1, 1)
    assert done[0].status == "completed"
    assert fake.PG.cancel_effects == 1


def test_same_key_concurrently_cancels_once(shop: Shop) -> None:
    payment = shop.paid("o1")

    def call() -> object:
        with with_tenant(shop.hanbit):
            return service.request_refund(
                shop.admin(), payment.pk, amount=5000, reason="동시", idempotency_key="same"
            )

    results = run_together([call, call, call])
    refunds = [r for r in results if isinstance(r, Refund)]
    assert len(refunds) == 3, results
    assert {r.pk for r in refunds} == {refunds[0].pk}
    assert fake.PG.cancel_effects == 1


def test_reconcile_holds_payment_lock_until_completions_are_written(
    shop: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    """대조(`reconcile_refunds`)가 완료 합을 읽고 환불을 완료하는 사이 다른 쪽의 새 환불이
    끼지 못한다 — 끼면 같은 PG 취소 5,000원이 두 환불에 귀속된다(리뷰 영역 A)."""
    from django.db.models.query import QuerySet

    payment = shop.paid("o1")
    with with_tenant(shop.hanbit):
        fake.PG.fail("cancel", "lost")
        fake.PG.fail("fetch", "transient")
        first = service.request_refund(
            shop.admin(), payment.pk, amount=5000, reason="하나", idempotency_key="one"
        )
        assert first.status == "unknown"  # PG 취소 5,000원은 났고 우리는 모른다

    a_name = "reconcile-a"
    paused, release, b_done = threading.Event(), threading.Event(), threading.Event()
    original = QuerySet.aggregate

    def pausing(
        qs: QuerySet[Refund], *args: Any, **kwargs: Any
    ) -> dict[str, Any]:  # Any: aggregate 인자·결과 그대로
        found = original(qs, *args, **kwargs)
        if qs.model is Refund and threading.current_thread().name == a_name:
            paused.set()  # 완료 합을 읽었다 — 여기서 멈춘다
            assert release.wait(WAIT)
        return found

    monkeypatch.setattr(QuerySet, "aggregate", pausing)

    def reconcile() -> None:
        try:
            with with_tenant(shop.hanbit):
                service.reconcile_refunds(Payment.objects.get(pk=payment.pk))
        finally:
            connection.close()

    def second_refund() -> None:
        try:
            with with_tenant(shop.hanbit):
                fake.PG.fail("cancel", "uncertain")
                fake.PG.fail("fetch", "transient")
                service.request_refund(
                    shop.admin(), payment.pk, amount=5000, reason="둘", idempotency_key="two"
                )
        finally:
            b_done.set()
            connection.close()

    a = threading.Thread(target=reconcile, name=a_name)
    b = threading.Thread(target=second_refund, name="refund-b")
    a.start()
    assert paused.wait(WAIT)
    b.start()
    assert wait_blocked(b_done.is_set)  # A 가 결제 행을 쥐고 있어 B 의 새 환불은 기다린다
    release.set()
    a.join(WAIT)
    b.join(WAIT)
    assert not a.is_alive() and not b.is_alive()
    with with_tenant(shop.hanbit):
        statuses = sorted(Refund.objects.values_list("idempotency_key", "status"))
    assert statuses == [("one", "completed"), ("two", "unknown")]
    assert fake.PG.cancel_effects == 1
