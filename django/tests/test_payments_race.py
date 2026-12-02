"""환불 동시성 — 두 연결(PostgreSQL·MySQL). SQLite 는 행 잠금이 없어 건너뛴다.

같은 결제에 서로 다른 멱등 키로 전액 환불을 동시에 요청하면 결제 행 잠금이 가능액 계산을
직렬화한다 — 한 쪽만 예약되고 PG 취소는 한 번이다. 같은 키 동시 요청은 한 환불로 모인다.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator

import pytest
from django.db import connection

from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.payments import fake, service
from sandcorp_kit.payments.errors import RefundNotAllowed
from sandcorp_kit.payments.models import Refund
from tests.payments_helpers import Shop, open_shop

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
