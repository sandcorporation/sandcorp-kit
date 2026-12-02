"""결제 서비스 — 시작·승인·결속 검사·웹훅 적용·재조회·환불 예약(가짜 PG).

입구(HTTP·웹훅·관리 명령·작업)는 `test_payments_entrances.py`. 여기서는 규칙이 서비스 한 자리에서
모든 길에 같게 적용되는지 본다: 금액은 서버가 정하고, PG 가 진실이며, 쓰기는 판 번호 조건부다.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from datetime import timedelta
from typing import Any

import pytest

from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import Conflict, InsufficientScope, NotFound, Transient
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.payments import fake, service
from sandcorp_kit.payments.errors import (
    GatewayRejected,
    OrderNotPayable,
    PaymentMismatch,
    RefundNotAllowed,
    Uncertain,
)
from sandcorp_kit.payments.gateway import PgCancel, PgSnapshot
from sandcorp_kit.payments.models import Payment, PaymentEvent, Refund, WebhookEndpoint
from tests.payments_helpers import GATEWAY, Shop, open_shop, principal, result

pytestmark = pytest.mark.django_db


@pytest.fixture
def shop() -> Iterator[Shop]:
    yield from open_shop()


PG = fake.PG


def fetches() -> int:
    return sum(1 for op, _ in PG.calls if op == "fetch")


def reload(payment: Payment) -> Payment:
    return Payment._base_manager.get(pk=payment.pk)  # check_tenancy: allow — 문맥 밖 확인


def refund_row(pk: str) -> Refund:
    return Refund._base_manager.get(pk=pk)  # check_tenancy: allow — 문맥 밖 확인


SEEN: list[tuple[str, dict[str, object], str | None]] = []


@pytest.fixture(autouse=True)
def _spy_emit(monkeypatch: pytest.MonkeyPatch) -> None:
    """낸 사건(이름·페이로드·event_id)을 기록한다 — 구독자가 없어도 보인다."""
    SEEN.clear()
    original = service.emit  # type: ignore[attr-defined]

    def spy(name: str, **kwargs: Any) -> object:  # Any: emit 의 인자를 그대로 넘긴다
        SEEN.append((name, dict(kwargs["payload"]), kwargs.get("event_id")))
        return original(name, **kwargs)

    monkeypatch.setattr(service, "emit", spy)


def events(name: str) -> list[dict[str, object]]:
    return [payload for found, payload, _ in SEEN if found == name]


# --- 시작: 금액은 서버가 정한다 ---


def test_prepare_takes_amount_from_order_not_client(shop: Shop) -> None:
    payment = shop.start("o1")
    assert (payment.amount, payment.currency, payment.status) == (15000, "KRW", "ready")
    assert (payment.gateway, payment.adapter, payment.attempt) == (GATEWAY, "fake", 1)
    assert payment.name == "주문 o1"
    assert PG.calls == []  # 시작은 PG 를 부르지 않는다


def test_prepare_reuses_open_payment_and_replaces_when_amount_changed(shop: Shop) -> None:
    first = shop.start("o1")
    assert shop.start("o1").pk == first.pk
    shop.prices["o1"] = 20000
    second = shop.start("o1")
    assert (second.pk != first.pk, second.attempt, second.amount) == (True, 2, 20000)
    assert reload(first).status == "expired"


def test_prepare_refuses_in_progress_or_paid_order(shop: Shop) -> None:
    shop.paid("o1")
    with with_tenant(shop.hanbit), pytest.raises(OrderNotPayable) as caught:
        service.prepare(shop.payer(), "order:o1", gateway=GATEWAY)
    assert caught.value.extra["status"] == "paid"


def test_prepare_after_failed_attempt_starts_a_new_one(shop: Shop) -> None:
    payment = shop.start("o1")
    PG.fail("confirm", "reject:REJECT_CARD_COMPANY")
    with with_tenant(shop.hanbit), pytest.raises(GatewayRejected):
        service.complete(shop.payer(), payment.pk, result(payment))
    assert reload(payment).status == "failed"
    again = shop.start("o1")
    assert (again.attempt, again.status) == (2, "ready")


@pytest.mark.parametrize("ref", ["order", "order:", ":o1", "nope:o1", "order:missing"])
def test_prepare_unknown_order_is_not_found(shop: Shop, ref: str) -> None:
    with with_tenant(shop.hanbit), pytest.raises(NotFound):
        service.prepare(shop.payer(), ref, gateway=GATEWAY)


def test_prepare_resolver_can_refuse_closed_order(shop: Shop) -> None:
    shop.closed.add("o1")
    with with_tenant(shop.hanbit), pytest.raises(Conflict):
        service.prepare(shop.payer(), "order:o1", gateway=GATEWAY)
    assert Payment._base_manager.count() == 0  # check_tenancy: allow


def test_prepare_requires_pay_scope(shop: Shop) -> None:
    with with_tenant(shop.hanbit), pytest.raises(InsufficientScope):
        service.prepare(principal(shop.hanbit, "payments.read"), "order:o1", gateway=GATEWAY)


# --- 승인 ---


def test_complete_marks_paid_and_emits_once(shop: Shop) -> None:
    payment = shop.paid("o1")
    assert (payment.status, payment.version) == ("paid", 1)
    assert payment.pg_tid.startswith("fake_tid_")
    assert payment.paid_at is not None
    assert payment.raw["status"] == "paid"
    [event] = events("payments.payment.paid")
    assert event["payment"] == payment.pk
    assert event["amount"] == 15000


def test_complete_is_idempotent_and_does_not_call_pg_again(shop: Shop) -> None:
    payment = shop.paid("o1")
    calls = len(PG.calls)
    with with_tenant(shop.hanbit):
        again = service.complete(shop.payer(), payment.pk, result(payment))
    assert (again.status, again.version) == ("paid", 1)
    assert len(PG.calls) == calls
    assert len(events("payments.payment.paid")) == 1


@pytest.mark.parametrize(
    ("override", "reason"), [({"amount": "1"}, "amount"), ({"orderId": "x"}, "payment_id")]
)
def test_complete_with_forged_client_result_flags_and_never_calls_pg(
    shop: Shop, override: dict[str, str], reason: str
) -> None:
    payment = shop.start("o1")
    with with_tenant(shop.hanbit), pytest.raises(PaymentMismatch) as caught:
        service.complete(shop.payer(), payment.pk, result(payment, **override))
    assert reason in caught.value.extra["reasons"]
    assert PG.calls == []
    stored = reload(payment)
    assert (stored.status, stored.mismatch) == ("ready", reason)


def test_pg_amount_differs_from_order_is_mismatch_and_not_applied(shop: Shop) -> None:
    """고객이 결제창에서 다른 금액을 냈다 — PG 재조회 결과로 결제를 덮지 않는다."""
    payment = shop.start("o1")
    PG.pay(payment.pk, 1)
    with with_tenant(shop.hanbit), pytest.raises(PaymentMismatch):
        service.refetch(payment)
    stored = reload(payment)
    assert (stored.status, stored.amount, stored.version) == ("ready", 15000, 0)
    assert "amount" in stored.mismatch
    assert not events("payments.payment.paid")


def test_pg_store_differs_is_mismatch(shop: Shop) -> None:
    payment = shop.start("o1")
    PG.pay(payment.pk, 15000)
    Payment._base_manager.filter(pk=payment.pk).update(store_id="another-store")
    with with_tenant(shop.hanbit), pytest.raises(PaymentMismatch) as caught:
        service.refetch(reload(payment))
    assert "store_id" in caught.value.extra["reasons"]


def test_pg_tid_change_after_paid_is_mismatch(shop: Shop) -> None:
    payment = shop.paid("o1")
    PG.get(payment.pk).pg_tid = "fake_tid_other"
    with with_tenant(shop.hanbit), pytest.raises(PaymentMismatch) as caught:
        service.refetch(reload(payment))
    assert "pg_tid" in caught.value.extra["reasons"]
    assert reload(payment).pg_tid == payment.pg_tid


def test_rejected_confirm_fails_the_payment(shop: Shop) -> None:
    payment = shop.start("o1")
    PG.fail("confirm", "reject:REJECT_CARD_PAYMENT")
    with with_tenant(shop.hanbit), pytest.raises(GatewayRejected) as caught:
        service.complete(shop.payer(), payment.pk, result(payment))
    assert caught.value.pg_code == "REJECT_CARD_PAYMENT"
    assert reload(payment).status == "failed"


def test_confirm_lost_response_is_settled_by_refetch(shop: Shop) -> None:
    """승인은 PG 에서 됐는데 응답을 잃었다 — `unknown` 을 거쳐 재조회로 paid 가 된다."""
    payment = shop.start("o1")
    PG.fail("confirm", "lost")
    with with_tenant(shop.hanbit):
        done = service.complete(shop.payer(), payment.pk, result(payment))
    assert done.status == "paid"
    assert len([1 for op, _ in PG.calls if op == "confirm"]) == 1
    assert len(events("payments.payment.paid")) == 1


def test_confirm_never_reached_pg_goes_back_to_ready(shop: Shop) -> None:
    payment = shop.start("o1")
    PG.fail("confirm", "uncertain")  # 효과 없음 — PG 에 기록이 없다
    with with_tenant(shop.hanbit):
        done = service.complete(shop.payer(), payment.pk, result(payment))
    assert done.status == "ready"
    PG.reset()
    with with_tenant(shop.hanbit):
        assert service.complete(shop.payer(), payment.pk, result(payment)).status == "paid"


def test_confirm_unknown_when_refetch_also_fails(shop: Shop) -> None:
    payment = shop.start("o1")
    PG.fail("confirm", "lost")
    PG.fail("fetch", "transient")
    with with_tenant(shop.hanbit), pytest.raises(Uncertain):
        service.complete(shop.payer(), payment.pk, result(payment))
    assert reload(payment).status == "unknown"
    with with_tenant(shop.hanbit):  # 주기 재조회가 확정한다
        assert service.refetch(reload(payment)).status == "paid"


def test_already_processed_in_pg_is_reconciled_not_failed(shop: Shop) -> None:
    payment = shop.start("o1")
    PG.pay(payment.pk, 15000)  # 다른 길(웹훅 전)로 PG 에서는 이미 결제됨
    with with_tenant(shop.hanbit):
        assert service.complete(shop.payer(), payment.pk, result(payment)).status == "paid"


# --- 상태 순서·판 번호 ---


def test_refetch_same_state_writes_nothing(shop: Shop) -> None:
    payment = shop.paid("o1")
    with with_tenant(shop.hanbit):
        again = service.refetch(payment)
    assert again.version == payment.version
    assert len(events("payments.payment.paid")) == 1


def test_state_regression_from_pg_is_flagged_not_written(shop: Shop) -> None:
    """웹훅이 뒤늦게 와 PG 가 예전 상태를 말하는 경우 — 결제를 되돌리지 않는다."""
    payment = shop.paid("o1")
    PG.set_status(payment.pk, "pending")
    with with_tenant(shop.hanbit), pytest.raises(PaymentMismatch) as caught:
        service.refetch(payment)
    assert caught.value.extra["reasons"] == "regressed"
    assert reload(payment).status == "paid"


def test_conditional_write_loses_race_and_refetches(shop: Shop) -> None:
    """읽은 뒤 다른 쪽이 먼저 썼다(판 번호가 달라짐) — PG 를 다시 조회해 되풀이한다."""
    payment = shop.start("o1")
    PG.pay(payment.pk, 15000, status="pending")
    bumped: list[str] = []

    def other_writer(order_id: str) -> None:
        if not bumped:  # 첫 조회 직후 다른 쪽이 먼저 쓴다
            bumped.append(order_id)
            Payment._base_manager.filter(pk=order_id).update(version=5)  # check_tenancy: allow
            PG.set_status(order_id, "paid")

    PG.before_fetch = other_writer
    with with_tenant(shop.hanbit):
        done = service.refetch(payment)
    assert (done.status, done.version) == ("paid", 6)
    assert fetches() == 2  # 한 번은 낡은 판, 한 번은 재조회
    assert len(events("payments.payment.paid")) == 1


def test_conditional_write_gives_up_after_three_and_defers_to_job(
    shop: Shop, caplog: pytest.LogCaptureFixture
) -> None:
    payment = shop.start("o1")
    PG.pay(payment.pk, 15000, status="pending")

    def always_busy(order_id: str) -> None:
        Payment._base_manager.filter(pk=order_id).update(  # check_tenancy: allow
            version=Payment._base_manager.get(pk=order_id).version + 1  # check_tenancy: allow
        )

    PG.before_fetch = always_busy
    with caplog.at_level(logging.WARNING, logger="sandcorp_kit.ops"), with_tenant(shop.hanbit):
        service.refetch(payment)
    assert fetches() == service.MAX_TRIES  # 처음 한 번 + 낡은 판마다 다시 조회
    assert any("주기 재조회" in r.getMessage() for r in caplog.records)
    assert reload(payment).status == "ready"  # 쓰지 못했다 — 잘못된 상태를 쓰지 않는다


def test_pg_cancel_by_operator_updates_payment_and_emits_cancelled(shop: Shop) -> None:
    payment = shop.paid("o1")
    PG.set_status(payment.pk, "cancelled")
    with with_tenant(shop.hanbit):
        service.refetch(payment)
    assert reload(payment).status == "cancelled"
    assert len(events("payments.payment.cancelled")) == 1


def interleave(monkeypatch: pytest.MonkeyPatch, other: Callable[[], object]) -> list[int]:
    """첫 `_apply`(읽은 판으로 저장하려는 쪽) 직전에 다른 쪽(`other`)이 먼저 끝나게 끼워 넣는다 —
    장벽으로 맞춘 갱신 순서 시험(F4). 돌려주는 목록에 끼워 넣은 횟수가 쌓인다."""
    real = service._apply
    hits: list[int] = []

    def wrapped(payment: Payment, snap: PgSnapshot) -> Payment | None:
        if not hits:
            hits.append(1)
            other()
        return real(payment, snap)

    monkeypatch.setattr(service, "_apply", wrapped)
    return hits


def test_late_paid_write_cannot_undo_cancelled_from_webhook(
    shop: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A 가 paid 를 조회한 뒤 멈춘다 → B(취소 웹훅)가 cancelled 저장 → A 의 저장은 영향 행 0 →
    재조회 → 최종 cancelled(되돌림 0)."""
    payment = shop.start("o1")
    PG.pay(payment.pk, 15000)
    endpoint = endpoint_for(shop)

    def cancel_webhook() -> None:
        PG.set_status(payment.pk, "cancelled")
        service.receive_webhook(endpoint, payment.pk, "evt-cancel")

    hits = interleave(monkeypatch, cancel_webhook)
    with with_tenant(shop.hanbit):
        done = service.refetch(payment)
    assert hits == [1]
    assert (done.status, reload(payment).status) == ("cancelled", "cancelled")
    assert events("payments.payment.paid") == []  # 낡은 paid 가 쓰이지 않았다
    assert len(events("payments.payment.cancelled")) == 1


def test_periodic_refetch_overlapping_refund_response_writes_once(
    shop: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    """환불 응답 저장과 주기 재조회가 겹쳐도 같은 결과 — 쓰기는 한 번, 환불은 완료."""
    payment = shop.paid("o1")

    def periodic() -> None:
        service.refetch(reload(payment))

    hits = interleave(monkeypatch, periodic)
    done = refund(shop, payment, 5000, "k1")
    assert hits == [1]
    stored = reload(payment)
    assert (done.status, stored.status, stored.cancelled_amount) == (
        "completed",
        "partial_cancelled",
        5000,
    )
    assert stored.version == 2  # 결제 1 → 일부 취소 2, 겹친 두 쪽이 한 번만 썼다


# --- 웹훅 적용 ---


def endpoint_for(shop: Shop, tenant: Tenant | None = None) -> WebhookEndpoint:
    with with_tenant(tenant or shop.hanbit):
        endpoint, _ = service.create_webhook_endpoint(GATEWAY)
    return endpoint


def test_webhook_refetches_and_never_trusts_body_state(shop: Shop) -> None:
    payment = shop.start("o1")
    PG.pay(payment.pk, 15000)
    endpoint = endpoint_for(shop)
    with with_tenant(shop.hanbit):
        outcome = service.receive_webhook(endpoint, payment.pk, "evt-1")
    assert (outcome.status, outcome.applied) == ("ok", True)
    assert reload(payment).status == "paid"
    assert fetches() == 1


def test_webhook_duplicate_event_id_is_dropped_without_refetch(shop: Shop) -> None:
    payment = shop.start("o1")
    PG.pay(payment.pk, 15000)
    endpoint = endpoint_for(shop)
    with with_tenant(shop.hanbit):
        service.receive_webhook(endpoint, payment.pk, "evt-1")
        again = service.receive_webhook(endpoint, payment.pk, "evt-1")
    assert again.status == "duplicate"
    assert fetches() == 1
    assert PaymentEvent._base_manager.count() == 1


def test_webhook_without_event_id_refetches_every_time_but_writes_once(shop: Shop) -> None:
    payment = shop.start("o1")
    PG.pay(payment.pk, 15000)
    endpoint = endpoint_for(shop)
    with with_tenant(shop.hanbit):
        first = service.receive_webhook(endpoint, payment.pk, None)
        second = service.receive_webhook(endpoint, payment.pk, None)
        third = service.receive_webhook(endpoint, payment.pk, None)
    assert [o.applied for o in (first, second, third)] == [True, False, False]
    assert fetches() == 3
    assert reload(payment).version == 1
    assert PaymentEvent._base_manager.count() == 0
    assert len(events("payments.payment.paid")) == 1


def test_webhook_out_of_order_keeps_latest_pg_truth(shop: Shop) -> None:
    """paid 알림이 cancelled 알림보다 늦게 와도 결과는 PG 의 지금 상태다."""
    payment = shop.start("o1")
    PG.pay(payment.pk, 15000)
    endpoint = endpoint_for(shop)
    PG.set_status(payment.pk, "cancelled")
    with with_tenant(shop.hanbit):
        service.receive_webhook(endpoint, payment.pk, "evt-paid")  # 늦게 도착한 paid 알림
    assert reload(payment).status == "cancelled"


def test_webhook_failure_to_refetch_is_not_remembered(shop: Shop) -> None:
    payment = shop.start("o1")
    PG.pay(payment.pk, 15000)
    endpoint = endpoint_for(shop)
    PG.fail("fetch", "transient")
    with with_tenant(shop.hanbit), pytest.raises(Transient):
        service.receive_webhook(endpoint, payment.pk, "evt-1")
    assert PaymentEvent._base_manager.count() == 0  # PG 가 다시 보낼 때 처리된다
    with with_tenant(shop.hanbit):
        assert service.receive_webhook(endpoint, payment.pk, "evt-1").status == "ok"


def test_webhook_mismatch_is_remembered_and_flagged(shop: Shop) -> None:
    payment = shop.start("o1")
    PG.pay(payment.pk, 1)
    endpoint = endpoint_for(shop)
    with with_tenant(shop.hanbit), pytest.raises(PaymentMismatch):
        service.receive_webhook(endpoint, payment.pk, "evt-1")
    assert PaymentEvent._base_manager.count() == 1
    assert reload(payment).mismatch == "amount"


def test_webhook_for_unknown_or_other_tenant_payment_is_unknown(shop: Shop) -> None:
    other = shop.paid("o1", tenant=shop.dasom)
    endpoint = endpoint_for(shop)  # 한빛의 주소
    with with_tenant(shop.hanbit):
        assert service.receive_webhook(endpoint, other.pk, None).status == "unknown_payment"
        assert service.receive_webhook(endpoint, "nope", None).status == "unknown_payment"
    assert fetches() == 0


# --- 테넌트 격리·읽기 ---


def test_other_tenant_cannot_read_or_complete_payment(shop: Shop) -> None:
    payment = shop.start("o1")
    with with_tenant(shop.dasom):
        with pytest.raises(NotFound):
            service.get_payment(shop.payer(shop.dasom), payment.pk)
        with pytest.raises(NotFound):
            service.complete(shop.payer(shop.dasom), payment.pk, result(payment))
    assert PG.calls == []


def test_read_needs_scope(shop: Shop) -> None:
    payment = shop.start("o1")
    with with_tenant(shop.hanbit), pytest.raises(InsufficientScope):
        service.get_payment(principal(shop.hanbit, "payments.pay"), payment.pk)


# --- 환불 ---


def refund(
    shop: Shop, payment: Payment, amount: int, key: str, *, who: Principal | None = None
) -> Refund:
    with with_tenant(shop.hanbit):
        return service.request_refund(
            who or shop.admin(), payment.pk, amount=amount, reason="고객 요청", idempotency_key=key
        )


def test_full_refund_cancels_payment_and_emits(shop: Shop) -> None:
    payment = shop.paid("o1")
    done = refund(shop, payment, 15000, "k1")
    assert (done.status, done.amount) == ("completed", 15000)
    assert done.pg_cancel_id.startswith("fake_cancel_")
    assert done.requested_by_user == "admin"
    assert reload(payment).status == "cancelled"
    assert PG.cancel_effects == 1
    assert len(events("payments.refund.completed")) == 1
    assert len(events("payments.payment.cancelled")) == 1


def test_partial_refunds_until_balance_is_gone(shop: Shop) -> None:
    payment = shop.paid("o1")
    refund(shop, payment, 5000, "k1")
    assert reload(payment).status == "partial_cancelled"
    assert reload(payment).cancelled_amount == 5000
    with pytest.raises(RefundNotAllowed) as caught:
        refund(shop, payment, 10001, "k2")
    assert (caught.value.extra["reason"], caught.value.extra["available"]) == ("exceeds", "10000")
    refund(shop, payment, 10000, "k3")
    assert reload(payment).status == "cancelled"


def test_refund_same_key_does_not_cancel_twice(shop: Shop) -> None:
    payment = shop.paid("o1")
    first = refund(shop, payment, 5000, "k1")
    again = refund(shop, payment, 5000, "k1")
    assert again.pk == first.pk
    assert PG.cancel_effects == 1
    assert Refund._base_manager.count() == 1  # check_tenancy: allow


def test_refund_same_key_different_amount_is_rejected(shop: Shop) -> None:
    payment = shop.paid("o1")
    refund(shop, payment, 5000, "k1")
    with pytest.raises(RefundNotAllowed) as caught:
        refund(shop, payment, 6000, "k1")
    assert caught.value.extra["reason"] == "idempotency"


@pytest.mark.parametrize("amount", [0, -1])
def test_refund_amount_must_be_positive(shop: Shop, amount: int) -> None:
    payment = shop.paid("o1")
    with pytest.raises(RefundNotAllowed):
        refund(shop, payment, amount, "k1")
    assert PG.cancel_effects == 0


@pytest.mark.parametrize("key", ["", "  ", "x" * 101])
def test_refund_needs_idempotency_key(shop: Shop, key: str) -> None:
    payment = shop.paid("o1")
    with pytest.raises(RefundNotAllowed) as caught:
        refund(shop, payment, 1000, key)
    assert caught.value.extra["reason"] == "idempotency"


def test_refund_requires_paid_state(shop: Shop) -> None:
    payment = shop.start("o1")
    with pytest.raises(RefundNotAllowed) as caught:
        refund(shop, payment, 1000, "k1")
    assert (caught.value.extra["reason"], caught.value.extra["status"]) == ("state", "ready")
    assert PG.calls == []


def test_refund_requires_refund_scope(shop: Shop) -> None:
    payment = shop.paid("o1")
    with pytest.raises(InsufficientScope):
        refund(shop, payment, 1000, "k1", who=shop.payer())
    assert Refund._base_manager.count() == 0  # check_tenancy: allow


def test_refund_of_other_tenant_payment_is_not_found(shop: Shop) -> None:
    payment = shop.paid("o1")
    with with_tenant(shop.dasom), pytest.raises(NotFound):
        service.request_refund(
            shop.admin(shop.dasom), payment.pk, amount=1000, reason="", idempotency_key="k1"
        )
    assert PG.cancel_effects == 0


def test_refund_reservation_blocks_second_refund_while_first_in_flight(shop: Shop) -> None:
    """응답을 못 받은 환불(`unknown`)이 가능액을 쥐고 있다 — 두 번째가 같은 돈을 또 빼지 못한다."""
    payment = shop.paid("o1")
    PG.fail("cancel", "uncertain")  # 효과 없이 응답 없음 → PG 에는 아직 취소가 없다
    first = refund(shop, payment, 15000, "k1")
    assert first.status == "unknown"
    with pytest.raises(RefundNotAllowed) as caught:
        refund(shop, payment, 1000, "k2")
    assert caught.value.extra["available"] == "0"
    assert PG.cancel_effects == 0


def test_refund_lost_response_is_confirmed_from_pg_cancels(shop: Shop) -> None:
    payment = shop.paid("o1")
    PG.fail("cancel", "lost")  # PG 에서는 취소됐는데 응답을 잃음
    done = refund(shop, payment, 5000, "k1")
    assert done.status == "completed"
    assert done.pg_cancel_id.startswith("fake_cancel_")
    assert PG.cancel_effects == 1
    assert reload(payment).cancelled_amount == 5000


def test_refund_unknown_is_settled_later_by_job_without_second_cancel(shop: Shop) -> None:
    payment = shop.paid("o1")
    PG.fail("cancel", "lost")
    PG.fail("fetch", "transient")  # 확정 재조회도 실패 → unknown 으로 남는다
    first = refund(shop, payment, 5000, "k1")
    assert first.status == "unknown"
    with with_tenant(shop.hanbit):
        report = service.refetch_open()
    assert report.checked == 1
    assert refund_row(first.pk).status == "completed"
    assert PG.cancel_effects == 1


def test_refund_resend_after_unsent_uses_same_key(shop: Shop) -> None:
    payment = shop.paid("o1")
    PG.fail("cancel", "transient")  # 요청이 나가지 않았다
    with pytest.raises(Transient):
        refund(shop, payment, 5000, "k1")
    assert Refund._base_manager.get().status == "reserved"
    again = refund(shop, payment, 5000, "k1")
    assert again.status == "completed"
    assert PG.cancel_effects == 1


def test_refund_rejected_by_pg_frees_the_reservation(shop: Shop) -> None:
    payment = shop.paid("o1")
    PG.fail("cancel", "reject:NOT_CANCELABLE_AMOUNT")
    with pytest.raises(GatewayRejected):
        refund(shop, payment, 5000, "k1")
    assert Refund._base_manager.get().status == "failed"
    assert refund(shop, payment, 15000, "k2").status == "completed"


def test_already_cancelled_in_pg_is_reconciled_to_completed(shop: Shop) -> None:
    """PG 가 「이미 취소됨」으로 답한다 — 취소 합계로 환불을 확정하고 취소를 다시 보내지 않는다."""
    payment = shop.paid("o1")
    order = PG.get(payment.pk)
    order.cancels.append(PgCancel("fake_cancel_prior", 15000))  # 앞 시도의 취소(키 모름)
    order.status = "cancelled"
    done = refund(shop, payment, 15000, "k1")
    assert done.status == "completed"
    assert done.pg_cancel_id == "fake_cancel_prior"
    assert PG.cancel_effects == 0
    assert reload(payment).status == "cancelled"


# --- 주기 재조회 ---


def test_refetch_open_settles_pending_and_counts(shop: Shop) -> None:
    done = shop.start("o1")
    waiting = shop.start("o2")
    PG.pay(done.pk, 15000)  # 결제창에서 결제 → 아직 키트는 모름(ready)
    Payment._base_manager.filter(pk=done.pk).update(status="pending")  # check_tenancy: allow
    Payment._base_manager.filter(pk=waiting.pk).update(status="pending")  # check_tenancy: allow
    PG.pay(waiting.pk, 30000, status="pending")
    with with_tenant(shop.hanbit):
        report = service.refetch_open()
    assert (report.checked, report.changed, report.stuck) == (
        2,
        2,
        0,
    )  # pending 도 PG 거래 id 를 쓴다
    assert reload(done).status == "paid"
    assert reload(waiting).status == "pending"


def test_refetch_open_skips_other_tenants_and_closed_payments(shop: Shop) -> None:
    shop.paid("o1")
    other = shop.start("o1", tenant=shop.dasom)
    Payment._base_manager.filter(pk=other.pk).update(status="pending")  # check_tenancy: allow
    PG.pay(other.pk, 15000)
    with with_tenant(shop.hanbit):
        report = service.refetch_open()
    assert report.checked == 0
    assert reload(other).status == "pending"


def test_refetch_open_alerts_after_24_hours(shop: Shop, caplog: pytest.LogCaptureFixture) -> None:
    clock = FixedClock()
    with use_clock(clock):
        payment = shop.start("o1")
        Payment._base_manager.filter(pk=payment.pk).update(status="pending")  # check_tenancy: allow
        PG.pay(payment.pk, 15000, status="pending")
        clock.advance(int(timedelta(hours=25).total_seconds()))
        with caplog.at_level(logging.ERROR, logger="sandcorp_kit.ops"), with_tenant(shop.hanbit):
            report = service.refetch_open()
    assert report.stuck == 1
    assert any("24시간" in r.getMessage() for r in caplog.records)


def test_refetch_open_survives_pg_failure_and_mismatch(shop: Shop) -> None:
    first = shop.start("o1")
    second = shop.start("o2")
    for payment in (first, second):
        Payment._base_manager.filter(pk=payment.pk).update(status="pending")  # check_tenancy: allow
    PG.pay(first.pk, 15000)
    PG.pay(second.pk, 1)  # 금액 불일치
    PG.fail("fetch", "transient")
    with with_tenant(shop.hanbit):
        report = service.refetch_open()
    assert report.checked == 2
    assert reload(first).status == "pending"  # 조회가 실패해도 상태를 건드리지 않는다
    with with_tenant(shop.hanbit):
        service.refetch_open()
    assert reload(first).status == "paid"
    assert "amount" in reload(second).mismatch


# --- 비밀·개인정보 비노출 ---


def test_secrets_not_in_logs_repr_or_errors(shop: Shop, caplog: pytest.LogCaptureFixture) -> None:
    from sandcorp_kit.payments.http import payment_json

    caplog.set_level(logging.DEBUG)
    payment = shop.paid("o1")
    PG.set_status(payment.pk, "pending")
    with with_tenant(shop.hanbit), pytest.raises(PaymentMismatch) as caught:
        service.refetch(payment)
    stored = reload(payment)
    shown = "\n".join(
        [
            repr(stored),
            str(stored),
            str(caught.value),
            repr(caught.value.extra),
            repr({k: v for k, v in payment_json(stored).items() if k != "receipt_url"}),
            *[r.getMessage() for r in caplog.records],
        ]
    )
    assert stored.pg_tid not in shown
    assert "pg_tid" not in payment_json(stored)
    assert "raw" not in payment_json(stored)
    assert "mismatch" not in payment_json(stored)
