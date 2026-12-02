"""결제 정산 — 기간 열기·닫기·조정·마감 가드(저장·삭제·일괄 우회)·입구(HTTP·작업·명령).

기준 시각은 2026-12-02 00:00 UTC(= 한국 09시)라 「지난달」은 2026-11(한국 시간
11-01 00시 ~ 12-01 00시 = UTC 10-31 15시 ~ 11-30 15시)이다. 결제·환불 시각은 행에 직접 쓴다.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from io import StringIO
from typing import Any

import pytest
from django.conf import settings
from django.core.management import call_command
from django.db import IntegrityError
from django.test import Client, override_settings

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import Conflict, InvalidArgs, KitConfigError, NotFound, NotPermitted
from sandcorp_kit.core.ext.testing import for_this_test
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.scoped import scoped_bulk_create
from sandcorp_kit.jobs.registry import JobContext
from sandcorp_kit.payments import jobs, service, settlement
from sandcorp_kit.payments.errors import PeriodClosed
from sandcorp_kit.payments.models import Payment, Refund, SettlementLine, SettlementPeriod
from sandcorp_kit.payments.settlement import FEE_RULES, TARGETS, LineDraft
from tests.payments_helpers import Shop, open_shop, principal
from tests.people import login, member

pytestmark = pytest.mark.django_db

NOW = datetime(2026, 12, 2, tzinfo=UTC)
NOV = (datetime(2026, 10, 31, 15, tzinfo=UTC), datetime(2026, 11, 30, 15, tzinfo=UTC))
IN_NOV = datetime(2026, 11, 10, 3, tzinfo=UTC)
IN_OCT = datetime(2026, 10, 31, 14, 59, tzinfo=UTC)  # 한국 시간 10월 31일 23:59
IN_DEC = datetime(2026, 11, 30, 15, tzinfo=UTC)  # 한국 시간 12월 1일 00:00 — 끝은 열린 구간 밖
HANBIT = {"X-Tenant": "hanbit"}
DASOM = {"X-Tenant": "dasom"}
SETTLE = ("payments.settle", "payments.settle_read")

SEEN: list[tuple[str, dict[str, object], str | None]] = []


@pytest.fixture(autouse=True)
def _spy_emit(monkeypatch: pytest.MonkeyPatch) -> None:
    SEEN.clear()
    original = settlement.emit  # type: ignore[attr-defined]

    def spy(name: str, **kwargs: Any) -> object:  # Any: emit 의 인자를 그대로 넘긴다
        SEEN.append((name, dict(kwargs["payload"]), kwargs.get("event_id")))
        return original(name, **kwargs)

    monkeypatch.setattr(settlement, "emit", spy)


@pytest.fixture(autouse=True)
def _no_demo_fee_rule() -> None:
    """데모 앱의 수수료 규칙(3%)이 키트 시험에 새지 않게 비운다 — 기본은 수수료 0."""
    for_this_test(FEE_RULES.override({}, clear=True))


@pytest.fixture(autouse=True)
def _clock() -> Iterator[FixedClock]:
    clock = FixedClock(NOW)
    with use_clock(clock):
        yield clock


@pytest.fixture
def shop() -> Iterator[Shop]:
    yield from open_shop()


def admin(tenant: Tenant, *scopes: str) -> Any:  # Any: 시험 도우미의 주체
    return principal(tenant, *(scopes or SETTLE), user="owner")


def closed_events() -> list[dict[str, object]]:
    return [payload for name, payload, _ in SEEN if name == "payments.settlement.closed"]


def pay(
    shop: Shop, order: str, amount: int, when: datetime, *, tenant: Tenant | None = None
) -> str:
    """주문을 승인까지 끝내고 결제 시각을 `when` 으로 쓴다."""
    who = tenant or shop.hanbit
    shop.prices[order] = amount
    payment = shop.paid(order, tenant=who)
    Payment._base_manager.filter(pk=payment.pk).update(paid_at=when)  # check_tenancy: allow
    return payment.pk


def refund(shop: Shop, payment_id: str, amount: int, key: str, when: datetime) -> None:
    """환불을 끝내고 완료 시각을 `when` 으로 쓴다(재조회가 바꾼 결제 시각은 되돌린다)."""
    before = Payment._base_manager.get(pk=payment_id).paid_at  # check_tenancy: allow
    with with_tenant(shop.hanbit):
        done = service.request_refund(
            shop.admin(), payment_id, amount=amount, reason="고객 요청", idempotency_key=key
        )
    Refund._base_manager.filter(pk=done.pk).update(completed_at=when)  # check_tenancy: allow
    Payment._base_manager.filter(pk=payment_id).update(paid_at=before)  # check_tenancy: allow


def open_nov(shop: Shop, tenant: Tenant | None = None) -> SettlementPeriod:
    with with_tenant(tenant or shop.hanbit):
        return settlement.open_period("2026-11", *NOV)


def rows(period: SettlementPeriod) -> list[tuple[str, str, int, int, int, int, int]]:
    with with_tenant(Tenant.objects.get(pk=period.tenant_id)):
        found = SettlementLine.objects.filter(period=period).order_by("target", "seq")
        return [(r.target, r.kind, r.seq, r.gross, r.refunded, r.fee, r.payout) for r in found]


def fresh(period: SettlementPeriod) -> SettlementPeriod:
    return SettlementPeriod._base_manager.get(pk=period.pk)  # check_tenancy: allow


def by_order_prefix() -> None:
    """정산 대상 = 주문 번호 첫 글자(a·b)."""

    def target(payment: Payment) -> str:
        return payment.order_ref.partition(":")[2][0]

    for_this_test(TARGETS.override({"default": target}))


def rate(percent: int) -> Callable[[LineDraft], int]:
    return lambda draft: (draft.gross - draft.refunded) * percent // 100


# --- 기간 열기 ---


def test_open_period_is_idempotent_and_guards_bounds(shop: Shop) -> None:
    first = open_nov(shop)
    assert (first.status, first.key) == ("open", "2026-11")
    assert open_nov(shop).pk == first.pk
    with with_tenant(shop.hanbit):
        with pytest.raises(Conflict) as same_key:
            settlement.open_period("2026-11", NOV[0], NOV[1] + timedelta(days=1))
        assert same_key.value.extra["reason"] == "bounds"
        with pytest.raises(Conflict) as overlap:
            settlement.open_period("x", NOV[0] + timedelta(days=3), NOV[1] + timedelta(days=3))
        assert overlap.value.extra["reason"] == "overlap"
        touching = settlement.open_period("2026-12", NOV[1], NOV[1] + timedelta(days=31))
        assert touching.status == "open"  # 끝과 시작이 맞닿는 것은 겹침이 아니다


@pytest.mark.parametrize(
    ("key", "start", "end"),
    [
        ("", NOV[0], NOV[1]),
        ("k" * 41, NOV[0], NOV[1]),
        ("k", NOV[0].replace(tzinfo=None), NOV[1]),
        ("k", NOV[1], NOV[0]),
        ("k", NOV[0], NOV[0]),
    ],
)
def test_open_period_rejects_bad_values(
    shop: Shop, key: str, start: datetime, end: datetime
) -> None:
    with with_tenant(shop.hanbit), pytest.raises(InvalidArgs):
        settlement.open_period(key, start, end)


def test_same_key_in_two_tenants_and_isolated_lines(shop: Shop) -> None:
    pay(shop, "o1", 15000, IN_NOV)
    pay(shop, "o2", 7000, IN_NOV, tenant=shop.dasom)
    a, b = open_nov(shop), open_nov(shop, shop.dasom)
    assert a.pk != b.pk
    with with_tenant(shop.hanbit):
        settlement.close_period(a)
    assert rows(a) == [("default", "regular", 0, 15000, 0, 0, 15000)]
    assert fresh(b).status == "open"  # 다른 학원 기간은 그대로
    with with_tenant(shop.dasom):
        settlement.close_period(b)
    assert rows(b) == [("default", "regular", 0, 7000, 0, 0, 7000)]


# --- 닫기 ---


def test_close_sums_sales_refunds_fee_per_target(shop: Shop) -> None:
    by_order_prefix()
    for_this_test(FEE_RULES.override({"default": rate(10)}))
    a1 = pay(shop, "a1", 20000, IN_NOV)
    pay(shop, "a2", 10000, IN_NOV + timedelta(days=1))
    b1 = pay(shop, "b1", 30000, IN_NOV)
    pay(shop, "a3", 99000, IN_OCT)  # 기간 앞
    pay(shop, "a4", 88000, IN_DEC)  # 끝 시각은 구간 밖
    refund(shop, a1, 5000, "r1", IN_NOV + timedelta(days=2))
    refund(shop, b1, 30000, "r2", IN_DEC)  # 다음 달에 환불 — 이 기간에는 안 센다
    period = open_nov(shop)
    with with_tenant(shop.hanbit):
        done = settlement.close_period(period)
    assert done.status == "closed" and done.closed_at == NOW
    assert rows(done) == [
        ("a", "regular", 0, 30000, 5000, 2500, 22500),
        ("b", "regular", 0, 30000, 0, 3000, 27000),
    ]
    [event] = closed_events()
    assert event == {
        "period": period.pk,
        "key": "2026-11",
        "lines": 2,
        "gross": 60000,
        "refunded": 5000,
        "fee": 5500,
        "payout": 49500,
    }


def test_close_ignores_unpaid_and_counts_cancelled_sales(shop: Shop) -> None:
    shop.start("o1")  # 시작만 한 결제
    cancelled = pay(shop, "o2", 30000, IN_NOV)
    refund(shop, cancelled, 30000, "full", IN_NOV)  # 전액 환불 → cancelled
    period = open_nov(shop)
    with with_tenant(shop.hanbit):
        settlement.close_period(period)
    assert rows(period) == [("default", "regular", 0, 30000, 30000, 0, 0)]


def test_close_with_no_payments_writes_no_lines_and_still_closes(shop: Shop) -> None:
    period = open_nov(shop)
    with with_tenant(shop.hanbit):
        assert settlement.close_period(period).status == "closed"
    assert rows(period) == []
    assert closed_events()[0]["lines"] == 0


def test_close_twice_is_noop_and_emits_once(shop: Shop) -> None:
    pay(shop, "o1", 15000, IN_NOV)
    period = open_nov(shop)
    with with_tenant(shop.hanbit):
        settlement.close_period(period)
        stale = settlement.close_period(period)  # 낡은 객체(open)로 또 닫기
    assert stale.status == "closed"
    assert len(closed_events()) == 1
    assert len(rows(period)) == 1


def test_close_by_person_needs_scope_end_of_period_and_tenant(shop: Shop) -> None:
    period = open_nov(shop)
    with with_tenant(shop.hanbit):
        with pytest.raises(NotPermitted):
            settlement.close(admin(shop.hanbit, "payments.read"), period.pk)
        with use_clock(FixedClock(NOV[1] - timedelta(seconds=1))):
            with pytest.raises(Conflict) as early:
                settlement.close(admin(shop.hanbit), period.pk)
            assert early.value.extra["reason"] == "state"
        assert settlement.close(admin(shop.hanbit), period.pk).status == "closed"
    with with_tenant(shop.dasom), pytest.raises(NotFound):
        settlement.close(admin(shop.dasom), period.pk)


def test_close_failure_leaves_closing_and_sweep_resumes(shop: Shop) -> None:
    pay(shop, "o1", 20000, IN_NOV)
    period = open_nov(shop)

    def broken(draft: LineDraft) -> int:
        raise RuntimeError("수수료 계산 중 죽음")

    with _fee(broken), with_tenant(shop.hanbit), pytest.raises(RuntimeError):
        settlement.close_period(period)
    assert fresh(period).status == "closing"
    assert closed_events() == []
    assert rows(period) == []  # 계산 도중 죽으면 줄도 남지 않는다(같은 트랜잭션)
    for_this_test(FEE_RULES.override({"default": rate(10)}))
    with with_tenant(shop.hanbit):
        report = settlement.sweep()
    assert (report.closed, report.resumed) == (1, 1)
    assert rows(period) == [("default", "regular", 0, 20000, 0, 2000, 18000)]
    assert len(closed_events()) == 1


def _fee(fn: Callable[[LineDraft], int]) -> Any:  # Any: 컨텍스트 관리자
    return FEE_RULES.override({"default": fn})


@pytest.mark.parametrize("bad", [1.5, "10", True, None])
def test_fee_rule_must_return_int(shop: Shop, bad: object) -> None:
    pay(shop, "o1", 20000, IN_NOV)
    period = open_nov(shop)
    with _fee(lambda draft: bad), with_tenant(shop.hanbit), pytest.raises(KitConfigError):  # type: ignore[arg-type,return-value]
        settlement.close_period(period)
    assert fresh(period).status == "closing"


def test_settlement_target_must_be_a_name(shop: Shop) -> None:
    pay(shop, "o1", 20000, IN_NOV)
    period = open_nov(shop)
    empty = TARGETS.override({"default": lambda payment: ""})
    with empty, with_tenant(shop.hanbit), pytest.raises(KitConfigError):
        settlement.close_period(period)


# --- 마감 뒤 불변: 모든 길 ---


@pytest.fixture
def closed(shop: Shop) -> SettlementPeriod:
    pay(shop, "o1", 15000, IN_NOV)
    period = open_nov(shop)
    with with_tenant(shop.hanbit):
        return settlement.close_period(period)


def line_of(period: SettlementPeriod) -> SettlementLine:
    with with_tenant(Tenant.objects.get(pk=period.tenant_id)):
        return SettlementLine.objects.get(period=period, kind="regular")


def test_closed_regular_line_cannot_be_saved_or_deleted(
    shop: Shop, closed: SettlementPeriod
) -> None:
    line = line_of(closed)
    with with_tenant(shop.hanbit):
        line.gross = 1
        with pytest.raises(PeriodClosed):
            line.save()
        with pytest.raises(PeriodClosed):
            line.save(update_fields=["gross"])
        with pytest.raises(PeriodClosed):
            line.delete()
    assert rows(closed) == [("default", "regular", 0, 15000, 0, 0, 15000)]


def test_closed_lines_resist_queryset_update_and_delete(
    shop: Shop, closed: SettlementPeriod
) -> None:
    with with_tenant(shop.hanbit):
        found = SettlementLine.objects.filter(period=closed)
        with pytest.raises(PeriodClosed):
            found.update(payout=0)
        with pytest.raises(PeriodClosed):
            found.delete()
        with pytest.raises(PeriodClosed):
            closed.lines.all().update(fee=9)  # 역참조 관리자도 같은 길
        with pytest.raises(PeriodClosed):
            SettlementLine.objects.all().delete()
    assert rows(closed)[0][-1] == 15000


def test_closed_lines_resist_bulk_update_and_bulk_create(
    shop: Shop, closed: SettlementPeriod
) -> None:
    now = NOW
    with with_tenant(shop.hanbit):
        line = line_of(closed)
        line.gross = 2
        with pytest.raises(PeriodClosed):
            SettlementLine.objects.bulk_update([line], ["gross"])
        regular = SettlementLine(period=closed, kind="regular", seq=0, target="z", created_at=now)
        with pytest.raises(PeriodClosed):
            SettlementLine.objects.bulk_create([regular])
        upsert = SettlementLine(
            period=closed, kind="adjustment", seq=1, target="z", gross=1, created_at=now
        )
        with pytest.raises(PeriodClosed):
            SettlementLine.objects.bulk_create(
                [upsert], update_conflicts=True, unique_fields=["id"], update_fields=["gross"]
            )
        from sandcorp_kit.core.scoped import scoped_bulk_update, scoped_update

        with pytest.raises(PeriodClosed):
            scoped_bulk_update(SettlementLine, [line], ["gross"])
        with pytest.raises(PeriodClosed):
            scoped_update(SettlementLine.objects.filter(period=closed), fee=1)
    assert rows(closed) == [("default", "regular", 0, 15000, 0, 0, 15000)]


def test_closed_period_can_still_take_adjustment_rows_by_bulk_create(
    shop: Shop, closed: SettlementPeriod
) -> None:
    with with_tenant(shop.hanbit):
        extra = SettlementLine(
            period=closed,
            kind="adjustment",
            seq=1,
            target="default",
            gross=-500,
            payout=-500,
            note="정정",
            created_at=NOW,
        )
        scoped_bulk_create(SettlementLine, [extra])
    assert len(rows(closed)) == 2


def test_closed_lines_resist_unscoped_admin_bypass(shop: Shop, closed: SettlementPeriod) -> None:
    with with_tenant(shop.hanbit):
        with pytest.raises(PeriodClosed):
            SettlementLine.unscoped(reason="시험").update(payout=0)
        with pytest.raises(PeriodClosed):
            SettlementPeriod.unscoped(reason="시험").update(key="x")
    assert fresh(closed).key == "2026-11"


def test_line_cannot_be_moved_into_a_closed_period(shop: Shop, closed: SettlementPeriod) -> None:
    with with_tenant(shop.hanbit):
        other = settlement.open_period("2026-12", NOV[1], NOV[1] + timedelta(days=31))
        mine = SettlementLine.objects.create(
            period=other, kind="regular", seq=0, target="m", created_at=NOW
        )
        with pytest.raises(PeriodClosed):
            SettlementLine.objects.filter(pk=mine.pk).update(period=closed)
        mine.period = closed
        with pytest.raises(PeriodClosed):
            mine.save()
        regular_into_closed = SettlementLine(
            period=closed, kind="regular", seq=0, target="n", created_at=NOW
        )
        with pytest.raises(PeriodClosed):
            regular_into_closed.save()


def test_closed_period_row_cannot_change_or_vanish(shop: Shop, closed: SettlementPeriod) -> None:
    with with_tenant(shop.hanbit):
        period = SettlementPeriod.objects.get(pk=closed.pk)
        period.ends_at += timedelta(days=1)
        with pytest.raises(PeriodClosed):
            period.save()
        with pytest.raises(PeriodClosed):
            SettlementPeriod.objects.filter(pk=closed.pk).update(status="open")
        with pytest.raises(PeriodClosed):
            period.delete()
        with pytest.raises(PeriodClosed):
            SettlementPeriod.objects.filter(pk=closed.pk).delete()
    assert fresh(closed).status == "closed"


def test_regular_line_is_unique_per_target_and_seq(shop: Shop) -> None:
    period = open_nov(shop)
    with with_tenant(shop.hanbit):

        def line() -> SettlementLine:
            return SettlementLine(period=period, kind="regular", seq=0, target="t", created_at=NOW)

        line().save()
        with pytest.raises(IntegrityError):
            line().save()


# --- 조정 ---


def test_adjust_adds_numbered_rows_and_leaves_regular_alone(
    shop: Shop, closed: SettlementPeriod
) -> None:
    who = admin(shop.hanbit)
    with with_tenant(shop.hanbit):
        one = settlement.adjust(
            who, closed.pk, target="default", gross=-3000, fee=-300, note="이중 결제 정정"
        )
        two = settlement.adjust(who, closed.pk, target="default", refunded=1000, note="늦은 환불")
        other = settlement.adjust(who, closed.pk, target="b", gross=500, note="새 대상")
    assert (one.seq, two.seq, other.seq) == (1, 2, 1)
    assert (one.payout, two.payout, one.kind) == (-2700, -1000, "adjustment")
    assert one.created_by == "owner"
    assert rows(closed) == [
        ("b", "adjustment", 1, 500, 0, 0, 500),
        ("default", "regular", 0, 15000, 0, 0, 15000),
        ("default", "adjustment", 1, -3000, 0, -300, -2700),
        ("default", "adjustment", 2, 0, 1000, 0, -1000),
    ]
    with with_tenant(shop.hanbit):
        two.note = "바꿈"  # 조정 줄도 한 번 쓰면 못 바꾼다
        with pytest.raises(PeriodClosed):
            two.save()


def test_adjust_guards(shop: Shop, closed: SettlementPeriod) -> None:
    with with_tenant(shop.hanbit):
        with pytest.raises(NotPermitted):
            settlement.adjust(admin(shop.hanbit, "payments.read"), closed.pk, target="t", note="n")
        with pytest.raises(InvalidArgs):
            settlement.adjust(admin(shop.hanbit), closed.pk, target="t", note=" ")
        with pytest.raises(InvalidArgs):
            settlement.adjust(admin(shop.hanbit), closed.pk, target="", note="n")
        with pytest.raises(InvalidArgs):
            settlement.adjust(admin(shop.hanbit), closed.pk, target="t", gross=1.5, note="n")  # type: ignore[arg-type]
        open_one = settlement.open_period("2026-12", NOV[1], NOV[1] + timedelta(days=31))
        with pytest.raises(Conflict) as still_open:
            settlement.adjust(admin(shop.hanbit), open_one.pk, target="t", note="n")
        assert still_open.value.extra["reason"] == "state"
    with with_tenant(shop.dasom), pytest.raises(NotFound):
        settlement.adjust(admin(shop.dasom), closed.pk, target="t", note="n")
    assert len(rows(closed)) == 1


def test_drift_finds_late_payment_and_adjust_clears_it(
    shop: Shop, closed: SettlementPeriod
) -> None:
    with with_tenant(shop.hanbit):
        assert settlement.drift(closed) == {}
    pay(shop, "late", 4000, IN_NOV)  # 닫은 뒤 늦게 확정된 결제(시각은 기간 안)
    with with_tenant(shop.hanbit):
        assert settlement.drift(closed) == {"default": {"gross": 4000, "refunded": 0, "fee": 0}}
        settlement.adjust(
            admin(shop.hanbit), closed.pk, target="default", gross=4000, note="늦은 결제"
        )
        assert settlement.drift(closed) == {}


def test_drift_needs_closed_period(shop: Shop) -> None:
    period = open_nov(shop)
    with with_tenant(shop.hanbit), pytest.raises(Conflict):
        settlement.drift(period)


# --- 작업 ---


def run_of(key: str, tenant: Tenant) -> JobContext:
    return JobContext(key, tenant, NOW, 1)


def test_monthly_job_opens_and_closes_last_month_once(shop: Shop) -> None:
    pay(shop, "o1", 15000, IN_NOV)
    ctx = run_of("payments.settlement.close", shop.hanbit)
    with with_tenant(shop.hanbit):
        assert jobs.close_month(ctx) == {"opened": 1, "closed": 1, "resumed": 0}
        assert jobs.close_month(ctx) == {"opened": 0, "closed": 0, "resumed": 0}  # 같은 회차 다시
    [period] = SettlementPeriod._base_manager.filter(tenant=shop.hanbit)  # check_tenancy: allow
    assert (period.key, period.status, period.starts_at, period.ends_at) == (
        "2026-11",
        "closed",
        NOV[0],
        NOV[1],
    )
    assert len(closed_events()) == 1
    assert not SettlementPeriod._base_manager.filter(
        tenant=shop.dasom
    ).exists()  # check_tenancy: allow


def test_monthly_job_in_january_closes_december_of_previous_year(
    shop: Shop, _clock: FixedClock
) -> None:
    _clock.at = datetime(2027, 1, 1, 0, 30, tzinfo=UTC)  # 한국 시간 1월 1일 09:30
    with with_tenant(shop.hanbit):
        jobs.close_month(run_of("payments.settlement.close", shop.hanbit))
    [period] = SettlementPeriod._base_manager.filter(tenant=shop.hanbit)  # check_tenancy: allow
    assert period.key == "2026-12"
    assert period.ends_at == datetime(2026, 12, 31, 15, tzinfo=UTC)


def test_sweep_job_closes_only_ended_periods(shop: Shop) -> None:
    ended = open_nov(shop)
    with with_tenant(shop.hanbit):
        running = settlement.open_period("2026-12", NOV[1], NOV[1] + timedelta(days=31))
        assert jobs.sweep_closing(run_of("payments.settlement.sweep", shop.hanbit)) == {
            "closed": 1,
            "resumed": 0,
        }
    assert (fresh(ended).status, fresh(running).status) == ("closed", "open")


def test_sweep_job_per_tenant_is_isolated(shop: Shop) -> None:
    mine, theirs = open_nov(shop), open_nov(shop, shop.dasom)
    with with_tenant(shop.hanbit):
        jobs.sweep_closing(run_of("payments.settlement.sweep", shop.hanbit))
    assert (fresh(mine).status, fresh(theirs).status) == ("closed", "open")


def test_jobs_are_declared() -> None:
    from sandcorp_kit.jobs import registry

    close_job = registry.get("payments.settlement.close")
    sweep_job = registry.get("payments.settlement.sweep")
    assert close_job is not None and sweep_job is not None
    assert (close_job.cron_text, close_job.scope) == ("0 3 1 * *", "tenant")
    assert sweep_job.missed == "skip"


# --- 관리 명령 ---


def test_command_close_and_drift_per_tenant(shop: Shop) -> None:
    pay(shop, "o1", 15000, IN_NOV)
    out = StringIO()
    call_command("kit_payments", "settlement", "close", "--tenant", "hanbit", stdout=out)
    assert "hanbit: 열림 1 닫힘 1 재개 0" in out.getvalue()
    with with_tenant(shop.hanbit):  # 관리 명령 입구도 같은 감사 — 행위자는 system
        closed_rows = AuditEvent.objects.filter(action="payments.settlement.closed")
        assert [e.actor_kind for e in closed_rows] == ["system"]
    assert not SettlementPeriod._base_manager.filter(
        tenant=shop.dasom
    ).exists()  # check_tenancy: allow
    pay(shop, "late", 2500, IN_NOV)
    out = StringIO()
    call_command("kit_payments", "settlement", "drift", "--period", "2026-11", stdout=out)
    text = out.getvalue()
    assert "hanbit: 차이 1곳" in text and "매출 +2500" in text
    assert "dasom: 기간 2026-11 없음" in text


def test_command_close_does_not_touch_closed_lines_again(shop: Shop) -> None:
    pay(shop, "o1", 15000, IN_NOV)
    call_command("kit_payments", "settlement", "close", stdout=StringIO())
    before = SettlementLine._base_manager.count()  # check_tenancy: allow
    call_command("kit_payments", "settlement", "close", stdout=StringIO())
    assert SettlementLine._base_manager.count() == before  # check_tenancy: allow


# --- HTTP ---


def api(client: Client, path: str, data: object, headers: dict[str, str]) -> Any:  # Any: 응답
    return client.post(path, data=data, content_type="application/json", headers=headers)


@pytest.fixture
def boss(shop: Shop) -> Client:
    return login(member(shop.hanbit, "boss", "admin"))


def test_http_list_detail_close_adjust_flow(shop: Shop, boss: Client) -> None:
    pay(shop, "o1", 15000, IN_NOV)
    period = open_nov(shop)
    listed = boss.get("/kit/payments/settlements", headers=HANBIT).json()
    assert [(p["key"], p["status"]) for p in listed["periods"]] == [("2026-11", "open")]
    closed = api(boss, f"/kit/payments/settlements/{period.pk}/close", {}, HANBIT)
    assert (closed.status_code, closed.json()["status"]) == (200, "closed")
    again = api(boss, f"/kit/payments/settlements/{period.pk}/close", {}, HANBIT)
    assert again.status_code == 200
    made = api(
        boss,
        f"/kit/payments/settlements/{period.pk}/adjustments",
        {"target": "default", "gross": -1000, "note": "정정"},
        HANBIT,
    )
    assert (made.status_code, made.json()["payout"], made.json()["seq"]) == (201, -1000, 1)
    shown = boss.get(f"/kit/payments/settlements/{period.pk}", headers=HANBIT).json()
    assert [(line["kind"], line["gross"]) for line in shown["lines"]] == [
        ("regular", 15000),
        ("adjustment", -1000),
    ]
    assert len(closed_events()) == 1
    with with_tenant(shop.hanbit):  # HTTP 입구 — 요청한 사람이 감사에 남는다
        audited = {e.action: e for e in AuditEvent.objects.filter(action__startswith="payments.")}
    assert audited["payments.settlement.closed"].via == "web"
    assert audited["payments.settlement.closed"].meta["by"]
    assert (
        audited["payments.settlement.adjusted"].meta["by"]
        == (audited["payments.settlement.closed"].meta["by"])
    )


def test_http_requires_login_scope_and_tenant(shop: Shop, boss: Client) -> None:
    period = open_nov(shop)
    base = f"/kit/payments/settlements/{period.pk}"
    body = json.dumps(
        {"target": "t", "note": "n"}
    )  # 본문은 올바르다 — 거절은 주체·스코프·테넌트 탓
    cases = (
        ("get", "/kit/payments/settlements"),
        ("get", base),
        ("post", f"{base}/close"),
        ("post", f"{base}/adjustments"),
    )

    def call(client: Client, method: str, path: str, headers: dict[str, str]) -> Any:  # Any: 응답
        if method == "get":
            return client.get(path, headers=headers)
        return client.post(path, data=body, content_type="application/json", headers=headers)

    for method, path in cases:
        assert call(Client(), method, path, HANBIT).status_code == 401, path
    staff = login(member(shop.hanbit, "kim", "staff"))  # 결제·조회만 — 정산 스코프 없음
    for method, path in cases:
        assert call(staff, method, path, HANBIT).status_code == 403, path
    outsider = login(member(shop.dasom, "park", "admin"))
    for method, path in cases[1:]:
        assert call(outsider, method, path, DASOM).status_code == 404, path
    assert fresh(period).status == "open"
    assert SettlementLine._base_manager.count() == 0  # check_tenancy: allow


def test_http_close_before_end_is_409_and_bad_bodies_are_400(shop: Shop, boss: Client) -> None:
    with with_tenant(shop.hanbit):
        running = settlement.open_period("2026-12", NOV[1], NOV[1] + timedelta(days=31))
    early = api(boss, f"/kit/payments/settlements/{running.pk}/close", {}, HANBIT)
    assert (early.status_code, early.json()["error"]) == (409, "settlement_conflict")
    period = open_nov(shop)
    api(boss, f"/kit/payments/settlements/{period.pk}/close", {}, HANBIT)
    path = f"/kit/payments/settlements/{period.pk}/adjustments"
    for body in (
        b"not json",
        {"gross": 1, "note": "n"},  # target 없음
        {"target": "t", "note": ""},
        {"target": "t", "gross": 1.5, "note": "n"},
        {"target": "t", "gross": "7", "note": "n"},
        {"target": "t", "gross": True, "note": "n"},
    ):
        got = boss.post(
            path,
            data=body if isinstance(body, bytes) else json.dumps(body),
            content_type="application/json",
            headers=HANBIT,
        )
        assert got.status_code == 400, body
    assert len(rows(period)) == 0


def test_http_methods_are_restricted(shop: Shop, boss: Client) -> None:
    period = open_nov(shop)
    assert boss.post("/kit/payments/settlements", headers=HANBIT).status_code == 405
    assert (
        boss.get(f"/kit/payments/settlements/{period.pk}/close", headers=HANBIT).status_code == 405
    )
    assert (
        boss.get(f"/kit/payments/settlements/{period.pk}/adjustments", headers=HANBIT).status_code
        == 405
    )


# --- 비밀·개인정보 ---


def test_settlement_outputs_carry_no_pg_secrets(shop: Shop, boss: Client) -> None:
    payment_id = pay(shop, "o1", 15000, IN_NOV)
    with with_tenant(shop.hanbit):
        tid = Payment.objects.get(pk=payment_id).pg_tid
    period = open_nov(shop)
    with with_tenant(shop.hanbit):
        settlement.close_period(period)
    shown = boss.get(f"/kit/payments/settlements/{period.pk}", headers=HANBIT).content.decode()
    listing = boss.get("/kit/payments/settlements", headers=HANBIT).content.decode()
    texts = [
        shown,
        listing,
        json.dumps(closed_events()),
        repr(fresh(period)),
        repr(line_of(period)),
    ]
    for text in texts:
        assert tid not in text
        assert "order:o1" not in text and payment_id not in text


def test_settings_keep_demo_override_isolated() -> None:
    """시험 도우미가 `SANDCORP_KIT` 를 바꿔도 이 파일의 시험이 서로 새지 않는다."""
    with override_settings(SANDCORP_KIT={**settings.SANDCORP_KIT, "SETTLEMENT_TZ": "UTC"}):
        start, end = settlement.month_window(2026, 11)
    assert (start, end) == (datetime(2026, 11, 1, tzinfo=UTC), datetime(2026, 12, 1, tzinfo=UTC))
    assert settlement.month_window(2026, 11) == NOV
