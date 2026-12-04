"""병합 전 리뷰(영역 A 결제) 고침 — 막힘 3 · 고칠 것 4 · 사소 1 의 재현 시험.

시험마다 리뷰 보고의 재현 방법을 그대로 따른다(가짜 PG). 서버 DB 경합은 `test_payments_race.py`.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime

import pytest

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import Transient
from sandcorp_kit.payments import fake, service, settlement
from sandcorp_kit.payments.errors import GatewayRejected, OrderNotPayable, PaymentMismatch
from sandcorp_kit.payments.gateway import PgSnapshot
from sandcorp_kit.payments.models import Payment, Refund
from sandcorp_kit.payments.prorate import Rounding, prorate
from tests.payments_helpers import GATEWAY, Shop, open_shop, principal, result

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


# --- 고칠 것: 예약에 머문 환불을 주기 작업이 다시 보낸다 ---


def _reserved_refund(shop: Shop, clock: FixedClock) -> tuple[Payment, Refund]:
    payment = shop.paid()
    PG.fail("cancel", "transient")  # 요청이 나가기 전에 실패 → reserved 로 되돌아온다
    with with_tenant(shop.hanbit):
        with pytest.raises(Transient):
            service.request_refund(
                shop.admin(), payment.pk, amount=5000, reason="x", idempotency_key="a"
            )
        refund = Refund.objects.get()
    assert refund.status == "reserved"
    return payment, refund


def test_worker_resends_a_reserved_refund_after_the_grace(shop: Shop) -> None:
    clock = FixedClock()
    with use_clock(clock):
        payment, refund = _reserved_refund(shop, clock)
        with with_tenant(shop.hanbit):
            early = service.refetch_open()  # 호출한 쪽이 보내는 중일 수 있는 동안은 건드리지 않는다
            assert (early.checked, PG.cancel_effects) == (0, 0)
            clock.advance(service.RESERVED_GRACE.total_seconds() + 1)
            report = service.refetch_open()
            assert (report.checked, report.changed) == (1, 1)
            assert Refund.objects.get(pk=refund.pk).status == "completed"
            assert Payment.objects.get(pk=payment.pk).status == "partial_cancelled"
    assert PG.cancel_effects == 1  # 같은 멱등 키 — PG 취소는 한 번


def test_worker_keeps_a_reserved_refund_when_pg_is_still_down(shop: Shop) -> None:
    clock = FixedClock()
    with use_clock(clock):
        _, refund = _reserved_refund(shop, clock)
        clock.advance(service.RESERVED_GRACE.total_seconds() + 1)
        PG.fail("cancel", "transient")
        with with_tenant(shop.hanbit):
            report = service.refetch_open()  # 조회 실패는 작업을 죽이지 않는다
            assert (report.checked, report.changed) == (1, 0)
            assert Refund.objects.get(pk=refund.pk).status == "reserved"
            assert service.refetch_open().changed == 1  # 다음 회차에 나간다
    assert PG.cancel_effects == 1


def test_worker_reports_a_refund_stuck_in_reserved(
    shop: Shop, caplog: pytest.LogCaptureFixture
) -> None:
    clock = FixedClock()
    with use_clock(clock):
        _reserved_refund(shop, clock)
        clock.advance(service.STUCK_AFTER.total_seconds() + 1)
        PG.fail("cancel", "transient")
        with caplog.at_level("ERROR", logger="sandcorp_kit.ops"), with_tenant(shop.hanbit):
            report = service.refetch_open()
    assert report.stuck == 1
    assert any("PG 에 보내지 못했다" in r.getMessage() for r in caplog.records)


def test_reserved_refund_is_listed_as_pending_for_the_account_check(shop: Shop) -> None:
    clock = FixedClock()
    with use_clock(clock):
        _reserved_refund(shop, clock)
    refunds = [p for p in service.record_source().pending() if p.source == "payments.refund"]
    assert [(p.adapter, p.count) for p in refunds] == [("fake", 1)]


# --- 고칠 것: 결제·환불·정산은 업무 감사(AuditEvent)를 남긴다 ---


def _audit(shop: Shop) -> list[AuditEvent]:
    with with_tenant(shop.hanbit):
        found = AuditEvent.objects.filter(action__startswith="payments.").order_by("at", "pk")
        return list(found)


def _actions(shop: Shop) -> list[str]:
    return [e.action for e in _audit(shop)]


def test_payment_and_refund_leave_audit_rows(shop: Shop) -> None:
    payment = shop.paid()
    with with_tenant(shop.hanbit):
        service.request_refund(
            shop.admin(), payment.pk, amount=5000, reason="개인 사정", idempotency_key="a"
        )
    actions = _actions(shop)
    for wanted in (
        "payments.payment.paid",
        "payments.refund.reserved",
        "payments.refund.completed",
        "payments.payment.partial_cancelled",
    ):
        assert wanted in actions
    reserved = next(e for e in _audit(shop) if e.action == "payments.refund.reserved")
    assert reserved.meta["by"] == shop.admin().user_id  # 누가 요청했는지


def test_audit_rows_carry_no_pg_ids_or_refund_reason(shop: Shop) -> None:
    payment = shop.paid()
    with with_tenant(shop.hanbit):
        service.request_refund(
            shop.admin(), payment.pk, amount=5000, reason="개인 사정", idempotency_key="a"
        )
        row = Payment.objects.get(pk=payment.pk)
        pg_id = row.pg_tid
    text = json.dumps([[e.changes, e.meta] for e in _audit(shop)], ensure_ascii=False)
    assert "개인 사정" not in text
    assert pg_id and pg_id not in text
    assert "pg_cancel" not in text


def test_unknown_back_to_ready_is_audited(shop: Shop) -> None:
    """요청이 PG 에 닿지 않은 `unknown` 이 재조회로 `ready` 로 돌아오는 전이도 감사 행을 남긴다."""
    payment = shop.start("o1")
    PG.fail("confirm", "uncertain")  # 효과 없음 — PG 에 기록이 없다
    with with_tenant(shop.hanbit):
        done = service.complete(shop.payer(), payment.pk, result(payment))
    assert done.status == "ready"
    assert _actions(shop).count("payments.payment.unknown") == 1
    ready = [e.changes["status"] for e in _audit(shop) if e.action == "payments.payment.ready"]
    assert ready == [["", "ready"], ["unknown", "ready"]]  # 처음 만듦, 그리고 돌아옴


def test_failed_refund_and_expired_payment_are_audited(shop: Shop) -> None:
    first = shop.start()
    shop.prices["o1"] = 20000
    shop.start()  # 값이 바뀌어 첫 결제를 만료
    assert "payments.payment.expired" in _actions(shop)
    shop.prices["o1"] = 10000
    payment = shop.paid("o2")
    PG.fail("cancel", "reject:EXCEED_CANCEL_AMOUNT")
    with with_tenant(shop.hanbit), pytest.raises(GatewayRejected):
        service.request_refund(
            shop.admin(), payment.pk, amount=5000, reason="x", idempotency_key="a"
        )
    assert "payments.refund.failed" in _actions(shop)
    assert first.pk


def test_settlement_open_close_adjust_are_audited(shop: Shop) -> None:
    lo, hi = datetime(2026, 10, 31, 15, tzinfo=UTC), datetime(2026, 11, 30, 15, tzinfo=UTC)
    boss = principal(shop.hanbit, "payments.settle", "payments.settle_read", user="owner")
    with use_clock(FixedClock(datetime(2026, 12, 2, tzinfo=UTC))), with_tenant(shop.hanbit):
        period = settlement.open_period("2026-11", lo, hi)
        settlement.close(boss, period.pk)
        settlement.adjust(boss, period.pk, target="t", gross=100, note="사유 원문")
    rows = [e for e in _audit(shop) if e.action.startswith("payments.settlement.")]
    by_action = {
        e.action: e for e in rows
    }  # 시계가 고정이라 같은 시각 — 순서가 아니라 집합으로 본다
    assert sorted(by_action) == [
        "payments.settlement.adjusted",
        "payments.settlement.closed",
        "payments.settlement.opened",
    ]
    assert by_action["payments.settlement.closed"].meta["by"] == "owner"
    assert by_action["payments.settlement.adjusted"].meta["by"] == "owner"
    assert by_action["payments.settlement.adjusted"].target_id == period.pk


def test_settlement_job_close_is_audited_as_system(shop: Shop) -> None:
    lo, hi = datetime(2026, 10, 31, 15, tzinfo=UTC), datetime(2026, 11, 30, 15, tzinfo=UTC)
    with use_clock(FixedClock(datetime(2026, 12, 2, tzinfo=UTC))), with_tenant(shop.hanbit):
        settlement.open_period("2026-11", lo, hi)
        settlement.close_due()
    closed = [e for e in _audit(shop) if e.action == "payments.settlement.closed"]
    assert len(closed) == 1
    assert closed[0].actor_kind == "system"


# --- 사소: 일할 계산은 정수만 받는다 ---


@pytest.mark.parametrize(
    ("used", "total", "unit"),
    [(0.5, 2, 1), (1, 2.0, 1), (True, 2, 1), (1, True, 1), (1, 2, 1.5), (1, 2, True)],
)
def test_prorate_rejects_non_integer_counts_and_units(
    used: object, total: object, unit: object
) -> None:
    with pytest.raises(ValueError):
        prorate(
            100,
            None,  # type: ignore[arg-type]
            None,  # type: ignore[arg-type]
            None,  # type: ignore[arg-type]
            basis="used_sessions",
            used=used,  # type: ignore[arg-type]
            total=total,  # type: ignore[arg-type]
            rounding=Rounding(unit, "ceil"),  # type: ignore[arg-type]
        )
