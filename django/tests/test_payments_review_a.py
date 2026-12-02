"""병합 전 리뷰(영역 A 결제) 고침 — 막힘 3 · 고칠 것 4 · 사소 1 의 재현 시험.

시험마다 리뷰 보고의 재현 방법을 그대로 따른다(가짜 PG). 서버 DB 경합은 `test_payments_race.py`.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace

import pytest

from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import Transient
from sandcorp_kit.payments import fake, service
from sandcorp_kit.payments.errors import GatewayRejected, OrderNotPayable, PaymentMismatch
from sandcorp_kit.payments.gateway import PgSnapshot
from sandcorp_kit.payments.models import Payment, Refund
from tests.payments_helpers import GATEWAY, Shop, open_shop

pytestmark = pytest.mark.django_db

PG = fake.PG


@pytest.fixture
def shop() -> Iterator[Shop]:
    yield from open_shop()


@pytest.fixture
def emitted(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    seen: list[str] = []
    original = service.emit  # type: ignore[attr-defined]

    def spy(name: str, **kwargs: object) -> object:
        seen.append(name)
        return original(name, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(service, "emit", spy)
    return seen


# --- 막힘 1: 이미 PG 에서 결제된 ready 결제를 만료시키지 않는다 ---


def test_prepare_keeps_payment_already_paid_at_pg(shop: Shop) -> None:
    first = shop.start()
    PG.pay(first.pk, first.amount)  # 결제창에서 결제했고 웹훅·complete 는 아직
    shop.prices["o1"] = 20000
    with with_tenant(shop.hanbit):
        with pytest.raises(OrderNotPayable):
            service.prepare(shop.payer(), "order:o1", gateway=GATEWAY)
        assert Payment.objects.get(pk=first.pk).status == "paid"  # 만료 대신 PG 가 말한 대로 저장
        assert Payment.objects.filter(order_ref="order:o1").count() == 1


def test_prepare_expires_and_restarts_when_pg_has_no_record(shop: Shop) -> None:
    first = shop.start()
    shop.prices["o1"] = 20000
    second = shop.start()
    with with_tenant(shop.hanbit):
        assert Payment.objects.get(pk=first.pk).status == "expired"
    assert (second.attempt, second.amount, second.status) == (2, 20000, "ready")


def test_prepare_with_pg_unreachable_does_not_expire(shop: Shop) -> None:
    first = shop.start()
    shop.prices["o1"] = 20000
    PG.fail("fetch", "transient")
    with with_tenant(shop.hanbit):
        with pytest.raises(Transient):
            service.prepare(shop.payer(), "order:o1", gateway=GATEWAY)
        assert Payment.objects.get(pk=first.pk).status == "ready"  # 확인 못 하면 건드리지 않는다


def test_prepare_with_gateway_change_also_checks_pg(shop: Shop) -> None:
    first = shop.start()
    PG.pay(first.pk, first.amount)
    with with_tenant(shop.hanbit):
        with pytest.raises(OrderNotPayable):
            service.prepare(shop.payer(), "order:o1", gateway="portone")
        assert Payment.objects.get(pk=first.pk).status == "paid"


# --- 막힘 3: 환불 PG 응답이 결제와 맞지 않으면 완료로 쓰지 않는다 ---


def _wrong_cancel(monkeypatch: pytest.MonkeyPatch, **changes: object) -> None:
    original = fake.FakeGateway.cancel

    def wrong(self: fake.FakeGateway, *args: object, **kwargs: object) -> PgSnapshot:
        return replace(original(self, *args, **kwargs), **changes)  # type: ignore[arg-type]

    monkeypatch.setattr(fake.FakeGateway, "cancel", wrong)


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"payment_id": "different-payment"}, "payment_id"),
        ({"amount": 1}, "amount"),
    ],
)
def test_refund_with_wrong_binding_is_not_completed(
    shop: Shop,
    monkeypatch: pytest.MonkeyPatch,
    emitted: list[str],
    changes: dict[str, object],
    reason: str,
) -> None:
    payment = shop.paid()
    _wrong_cancel(monkeypatch, **changes)
    with with_tenant(shop.hanbit):
        refund = service.request_refund(
            shop.admin(), payment.pk, amount=5000, reason="x", idempotency_key="a"
        )
        row = Payment.objects.get(pk=payment.pk)
    assert refund.status == "unknown"  # 완료로 쓰지 않고 예약을 쥔 채 남는다
    assert reason in row.mismatch
    assert "payments.refund.completed" not in emitted
    assert refund.completed_at is None


def test_reconcile_with_wrong_binding_completes_nothing(
    shop: Shop, monkeypatch: pytest.MonkeyPatch, emitted: list[str]
) -> None:
    payment = shop.paid()
    PG.fail("cancel", "lost")
    PG.fail("fetch", "transient")  # 응답을 잃고 대조 조회도 못 했다 → unknown
    with with_tenant(shop.hanbit):
        refund = service.request_refund(
            shop.admin(), payment.pk, amount=5000, reason="x", idempotency_key="a"
        )
        assert refund.status == "unknown"
        original = fake.FakeGateway.fetch

        def wrong(self: fake.FakeGateway, p: Payment) -> PgSnapshot:
            return replace(original(self, p), payment_id="other")

        monkeypatch.setattr(fake.FakeGateway, "fetch", wrong)
        with pytest.raises(PaymentMismatch):
            service.reconcile_refunds(payment)
        assert Refund.objects.get(pk=refund.pk).status == "unknown"
    assert "payments.refund.completed" not in emitted


def test_refund_rejected_after_binding_check_still_fails_normally(shop: Shop) -> None:
    payment = shop.paid()
    PG.fail("cancel", "reject:EXCEED_CANCEL_AMOUNT")
    with with_tenant(shop.hanbit):
        with pytest.raises(GatewayRejected):
            service.request_refund(
                shop.admin(), payment.pk, amount=5000, reason="x", idempotency_key="a"
            )
        assert Refund.objects.get().status == "failed"
