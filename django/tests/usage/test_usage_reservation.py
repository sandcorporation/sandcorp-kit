"""예약·정산·정리 — `reserve`·`settle`·`release`·`expire`·`prune`·`reconcile`.

규약은 spec/modules/usage.md 「예약·정산·정리」. 경합(동시 예약·교착)은
`test_usage_reservation_race`.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from io import StringIO
from typing import Any

import pytest
from django.conf import settings
from django.core.management import call_command
from django.test import override_settings

from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import InvalidArgs, KitConfigError, NotPermitted
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.transitions import IllegalTransition
from sandcorp_kit.jobs.registry import JobContext
from sandcorp_kit.jobs.registry import get as registered
from sandcorp_kit.usage import jobs, reservation, service
from sandcorp_kit.usage.errors import UnpricedModel, UsageLimitExceeded
from sandcorp_kit.usage.models import UsageBucket, UsageCounter, UsageReservation
from sandcorp_kit.usage.rules import Rule
from sandcorp_kit.usage.signals import limit_warned, reservation_expired
from sandcorp_kit.usage.values import Amounts, Usage
from tests.usage_helpers import NOON, principal, usage_rules
from tests.vectors import load

pytestmark = pytest.mark.django_db

REQ = Rule("llm.tenant.day", limit=5)
TOK = Rule("llm.tokens.day", limit=1000, measure="tokens")
COST = Rule("llm.cost.month", limit=1_000_000, measure="cost_usd", window="month")
MODEL = "fake:demo-small"
BIG = Amounts(requests=1, tokens=300, cost_usd=Decimal("0.25"))


@pytest.fixture
def hanbit() -> Tenant:
    return Tenant.objects.create(slug="hanbit", name="한빛")


@pytest.fixture
def sorae() -> Tenant:
    return Tenant.objects.create(slug="sorae", name="소라")


@contextmanager
def _world(tenant: Tenant, *rules: Rule, at: datetime = NOON) -> Iterator[FixedClock]:
    clock = FixedClock(at)
    with usage_rules(*rules), with_tenant(tenant), use_clock(clock):
        yield clock


def _reserve(tenant: Tenant, amounts: Amounts = BIG, **kw: Any) -> Any:
    return service.reserve(principal(tenant), call_type="chat", model=MODEL, amounts=amounts, **kw)


def _used() -> dict[str, tuple[int, int]]:
    return {c.rule_key: (c.used, c.reserved) for c in UsageCounter.objects.order_by("rule_key")}


def test_transition_table_matches_the_vector() -> None:
    assert reservation.RESERVATIONS.as_table() == load("usage/transitions.json")


def test_a_closed_reservation_cannot_be_reopened() -> None:
    with pytest.raises(IllegalTransition):
        reservation.RESERVATIONS.check("settled", "settle")
    with pytest.raises(IllegalTransition):
        reservation.RESERVATIONS.check("expired", "release")


def test_reserve_holds_every_matching_counter_without_touching_used(hanbit: Tenant) -> None:
    with _world(hanbit, REQ, TOK, COST):
        held = _reserve(hanbit)
        assert _used() == {
            "llm.cost.month": (0, 250_000),
            "llm.tenant.day": (0, 1),
            "llm.tokens.day": (0, 300),
        }
        row = UsageReservation.objects.get()
        assert (row.pk, row.status, row.expires_at) == (
            held.id,
            "open",
            NOON + timedelta(minutes=15),
        )
        assert row.amounts == {"requests": 1, "tokens": 300, "cost_usd": "0.250000"}
        assert [(h["rule"], h["measure"], h["amount"]) for h in row.holds] == [
            ("llm.cost.month", "cost_usd", 250_000),
            ("llm.tenant.day", "requests", 1),
            ("llm.tokens.day", "tokens", 300),
        ]
        assert UsageBucket.objects.count() == 0  # 확정 전에는 버킷에 쓰지 않는다


def test_reserve_over_the_limit_is_rejected_and_leaves_nothing(hanbit: Tenant) -> None:
    with _world(hanbit, REQ, TOK):
        _reserve(hanbit, Amounts(requests=1, tokens=700))
        before = _used()
        with pytest.raises(UsageLimitExceeded) as raised:
            _reserve(hanbit, Amounts(requests=1, tokens=301))  # 700 + 301 > 1000
        assert raised.value.extra["rule"] == "llm.tokens.day"
        assert _used() == before  # 앞 카운터(요청 수)에 올렸던 것도 되돌았다
        assert UsageReservation.objects.count() == 1


def test_reserve_counts_what_is_already_used_plus_reserved(hanbit: Tenant) -> None:
    with _world(hanbit, TOK):
        held = _reserve(hanbit, Amounts(tokens=600))
        service.settle(held, Usage(input=500, output=100))  # used 600
        _reserve(hanbit, Amounts(tokens=400))  # 600 + 0 + 400 == 1000 — 딱 한도
        with pytest.raises(UsageLimitExceeded):
            _reserve(hanbit, Amounts(tokens=1))


def test_a_reservation_row_exists_even_when_no_rule_matches(hanbit: Tenant) -> None:
    with _world(hanbit):
        held = _reserve(hanbit)
        row = UsageReservation.objects.get(pk=held.id)
        assert row.holds == [] and UsageCounter.objects.count() == 0
        assert service.settle(held, Usage(input=10, output=5)) is True
        bucket = UsageBucket.objects.get()
        assert (bucket.requests, bucket.input_tokens, bucket.output_tokens) == (1, 10, 5)


def test_soft_rules_never_block_and_warn_once(hanbit: Tenant) -> None:
    soft = Rule("llm.soft.day", limit=1, mode="soft")
    seen: list[dict[str, Any]] = []

    def receive(sender: object, **kwargs: Any) -> None:
        seen.append(kwargs)

    limit_warned.connect(receive)
    try:
        with _world(hanbit, soft):
            _reserve(hanbit)
            assert seen == []
            _reserve(hanbit)  # 1 + 1 > 1 — 막지 않고 경보
            _reserve(hanbit)
            assert _used() == {"llm.soft.day": (0, 3)}
    finally:
        limit_warned.disconnect(receive)
    assert [s["rule"] for s in seen] == ["llm.soft.day"]


def test_settle_moves_reserved_to_used_with_the_actual_values(hanbit: Tenant) -> None:
    with _world(hanbit, REQ, TOK, COST):
        held = _reserve(hanbit)
        assert service.settle(held, Usage(input=100, output=50)) is True
        # 토큰 150 · 비용 100×3 + 50×15 = 1050 / 10⁶ USD → 올림 마이크로달러 1050
        assert _used() == {
            "llm.cost.month": (1050, 0),
            "llm.tenant.day": (1, 0),
            "llm.tokens.day": (150, 0),
        }
        bucket = UsageBucket.objects.get()
        assert (bucket.requests, bucket.input_tokens, bucket.cost_usd) == (
            1,
            100,
            Decimal("0.001050"),
        )
        assert bucket.estimated_cost_usd == 0
        row = UsageReservation.objects.get()
        assert (row.status, row.closed_at) == ("settled", NOON)


def test_settle_may_go_over_the_limit_because_the_call_already_happened(hanbit: Tenant) -> None:
    with _world(hanbit, TOK):
        held = _reserve(hanbit, Amounts(tokens=100))
        service.settle(held, Usage(input=900, output=900))  # 실제가 예약보다 크다
        assert _used() == {"llm.tokens.day": (1800, 0)}


def test_a_zero_amount_reservation_still_holds_the_rule_so_settle_lands_in_used(
    hanbit: Tenant,
) -> None:
    """상한을 모르고(0) 잡은 예약도 맞는 규칙을 holds 에 남긴다 — 정산 실제 값이 카운터에 든다."""
    rule = Rule("llm.tokens.day", limit=100, measure="tokens")
    with _world(hanbit, rule):
        held = _reserve(hanbit, Amounts(requests=1, tokens=0))
        assert [
            (h["rule"], h["amount"]) for h in UsageReservation.objects.get(pk=held.id).holds
        ] == [("llm.tokens.day", 0)]
        assert service.settle(held, Usage(input=150)) is True
        assert _used() == {"llm.tokens.day": (150, 0)}


def test_a_zero_amount_reservation_is_not_blocked_by_an_already_full_counter(
    hanbit: Tenant,
) -> None:
    rule = Rule("llm.tokens.day", limit=100, measure="tokens")
    with _world(hanbit, rule):
        service.settle(_reserve(hanbit, Amounts(tokens=0)), Usage(input=150))  # used 150 > 100
        held = _reserve(hanbit, Amounts(tokens=0))  # 0 을 더하는 것은 넘침이 아니다
        assert service.release(held) is True
        assert _used() == {"llm.tokens.day": (150, 0)}


def test_settling_twice_is_a_noop_the_second_time(hanbit: Tenant) -> None:
    with _world(hanbit, REQ, TOK):
        held = _reserve(hanbit)
        assert service.settle(held, Usage(input=10)) is True
        snapshot = (_used(), UsageBucket.objects.get().requests)
        assert service.settle(held, Usage(input=999)) is False
        assert (_used(), UsageBucket.objects.get().requests) == snapshot


def test_release_gives_everything_back_and_writes_no_bucket(hanbit: Tenant) -> None:
    with _world(hanbit, REQ, TOK):
        held = _reserve(hanbit)
        assert service.release(held) is True
        assert _used() == {"llm.tenant.day": (0, 0), "llm.tokens.day": (0, 0)}
        assert UsageBucket.objects.count() == 0
        assert UsageReservation.objects.get().status == "released"
        assert service.release(held) is False
        assert service.settle(held, Usage()) is False


def test_charge_reserved_confirms_the_estimate_into_estimated_cost(hanbit: Tenant) -> None:
    with _world(hanbit, REQ, TOK, COST):
        held = _reserve(hanbit)
        assert service.settle(held, Usage(), charge_reserved=True) is True
        assert _used() == {
            "llm.cost.month": (250_000, 0),
            "llm.tenant.day": (1, 0),
            "llm.tokens.day": (300, 0),
        }
        bucket = UsageBucket.objects.get()
        assert (bucket.requests, bucket.input_tokens) == (1, 0)
        assert bucket.cost_usd == 0
        assert bucket.estimated_cost_usd == Decimal("0.250000")


def test_an_unpriced_model_under_a_hard_cost_rule_is_a_config_error(hanbit: Tenant) -> None:
    with _world(hanbit, REQ, COST):
        with pytest.raises(UnpricedModel):
            service.reserve(
                principal(hanbit), call_type="chat", model="nobody:mystery", amounts=BIG
            )
        assert UsageCounter.objects.count() == 0 and UsageReservation.objects.count() == 0
    soft = Rule("llm.cost.soft", limit=1, measure="cost_usd", mode="soft")
    with _world(hanbit, soft):  # soft 비용 규칙은 단가가 없어도 받는다
        service.reserve(principal(hanbit), call_type="chat", model="nobody:mystery", amounts=BIG)
    with _world(hanbit, REQ):  # 비용 규칙이 안 걸리면 단가가 없어도 받는다
        service.reserve(principal(hanbit), call_type="chat", model="nobody:mystery")


def test_reserve_inside_an_outer_atomic_is_a_config_error(hanbit: Tenant) -> None:
    off = {**settings.SANDCORP_KIT, "TESTING": False}
    with (
        _world(hanbit, REQ),
        override_settings(SANDCORP_KIT={**off, "USAGE": {"TZ": "Asia/Seoul"}}),
    ):
        with pytest.raises(KitConfigError):
            _reserve(hanbit)
        assert UsageReservation.objects.count() == 0


@pytest.mark.parametrize(
    "amounts",
    [
        Amounts(requests=-1),
        Amounts(tokens=-1),
        Amounts(cost_usd=Decimal(-1)),
        Amounts(cost_usd=Decimal("NaN")),
    ],
)
def test_bad_amounts_are_rejected_before_anything_is_written(
    hanbit: Tenant, amounts: Amounts
) -> None:
    with _world(hanbit, REQ):
        with pytest.raises(InvalidArgs):
            _reserve(hanbit, amounts)
        assert UsageCounter.objects.count() == 0


def test_a_non_positive_ttl_is_rejected(hanbit: Tenant) -> None:
    with _world(hanbit, REQ), pytest.raises(InvalidArgs):
        _reserve(hanbit, ttl=timedelta(0))


def _expired_signals() -> tuple[list[dict[str, Any]], Callable[[], object]]:
    seen: list[dict[str, Any]] = []

    def receive(sender: object, **kwargs: Any) -> None:
        seen.append(kwargs)

    reservation_expired.connect(receive)
    return seen, lambda: reservation_expired.disconnect(receive)


def test_expire_ignores_reservations_before_their_deadline(hanbit: Tenant) -> None:
    with _world(hanbit, REQ) as clock:
        _reserve(hanbit)
        clock.advance(14 * 60)
        assert service.expire() == reservation.ExpireReport()
        assert UsageReservation.objects.get().status == "open"


def test_expire_confirms_the_estimate_and_announces_it(hanbit: Tenant) -> None:
    seen, undo = _expired_signals()
    try:
        with _world(hanbit, REQ, TOK, COST) as clock:
            held = _reserve(hanbit)
            clock.advance(15 * 60)
            report = service.expire()
    finally:
        undo()
    with _world(hanbit, REQ, TOK, COST):
        assert (report.expired, report.skipped, report.failed, report.mismatches) == (1, 0, 0, ())
        assert _used() == {
            "llm.cost.month": (250_000, 0),
            "llm.tenant.day": (1, 0),
            "llm.tokens.day": (300, 0),
        }
        bucket = UsageBucket.objects.get()
        assert (bucket.requests, bucket.estimated_cost_usd) == (1, Decimal("0.25"))
        assert bucket.cost_usd == 0
        assert bucket.date.isoformat() == "2026-03-10"
        assert UsageReservation.objects.get().status == "expired"
    assert [(s["reservation"], s["call_type"], s["model"], s["tenant_id"]) for s in seen] == [
        (held.id, "chat", MODEL, str(hanbit.pk))
    ]
    assert seen[0]["amounts"] == {"requests": 1, "tokens": 300, "cost_usd": "0.250000"}


def test_expire_writes_the_bucket_on_the_reserved_day_even_with_no_rule(hanbit: Tenant) -> None:
    with _world(hanbit) as clock:
        _reserve(hanbit)
        clock.at = datetime(2026, 4, 2, 3, 0, tzinfo=UTC)  # 한 달 뒤
        service.expire()
        bucket = UsageBucket.objects.get()
        assert bucket.date.isoformat() == "2026-03-10"
        assert (bucket.requests, bucket.estimated_cost_usd) == (1, Decimal("0.25"))


def test_a_late_settle_after_expiry_is_false_and_changes_nothing(hanbit: Tenant) -> None:
    with _world(hanbit, REQ, TOK) as clock:
        held = _reserve(hanbit)
        clock.advance(16 * 60)
        service.expire()
        snapshot = (_used(), UsageBucket.objects.get().requests)
        assert service.settle(held, Usage(input=5)) is False
        assert (_used(), UsageBucket.objects.get().requests) == snapshot


def test_a_settle_that_lands_inside_the_expiry_signal_loses(hanbit: Tenant) -> None:
    """만료가 예약 행을 먼저 닫았으므로 같은 호출 안의 정산(신호 수신자)은 `False`."""
    results: list[bool] = []

    def receive(sender: object, **kwargs: Any) -> None:
        results.append(service.settle(held, Usage(input=9)))

    reservation_expired.connect(receive)
    try:
        with _world(hanbit, REQ, TOK) as clock:
            held = _reserve(hanbit)
            clock.advance(16 * 60)
            service.expire()
            assert results == [False]
            assert _used() == {"llm.tenant.day": (1, 0), "llm.tokens.day": (300, 0)}
    finally:
        reservation_expired.disconnect(receive)


def test_a_settle_that_lands_between_listing_and_expiring_wins(
    hanbit: Tenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`expire` 가 대상을 고른 뒤·확정하기 전에 정산이 끼면 정산이 이기고 만료는 건너뛴다."""
    real = reservation._expire_one

    def settle_first(reservation_id: int) -> int:
        assert service.settle(held, Usage(input=40, output=10)) is True
        return real(reservation_id)

    monkeypatch.setattr(reservation, "_expire_one", settle_first)
    with _world(hanbit, REQ, TOK) as clock:
        held = _reserve(hanbit)
        clock.advance(16 * 60)
        report = service.expire()
        assert (report.expired, report.failed) == (0, 0)
        assert _used() == {"llm.tenant.day": (1, 0), "llm.tokens.day": (50, 0)}
        assert UsageReservation.objects.get().status == "settled"
        assert UsageBucket.objects.get().estimated_cost_usd == 0


def test_a_failing_receiver_rolls_the_expiry_back_and_the_next_round_retries(
    hanbit: Tenant,
) -> None:
    def boom(sender: object, **kwargs: Any) -> None:
        raise RuntimeError("받는 쪽 오류")

    reservation_expired.connect(boom)
    try:
        with _world(hanbit, REQ) as clock:
            _reserve(hanbit)
            clock.advance(16 * 60)
            report = service.expire()
            assert (report.expired, report.failed) == (0, 1)
            assert UsageReservation.objects.get().status == "open"
            assert _used() == {"llm.tenant.day": (0, 1)}
    finally:
        reservation_expired.disconnect(boom)
    with _world(hanbit, REQ, at=NOON + timedelta(minutes=16)):
        assert service.expire().expired == 1


def test_reconcile_is_quiet_when_counters_agree_and_names_the_ones_that_do_not(
    hanbit: Tenant,
) -> None:
    with _world(hanbit, REQ, TOK):
        _reserve(hanbit)
        assert service.expire().mismatches == ()
        assert reservation.reconcile() == []
        UsageCounter.objects.filter(rule_key="llm.tokens.day").update(reserved=999)
        found = reservation.reconcile()
        assert [(m.rule, m.counter, m.reservations) for m in found] == [
            ("llm.tokens.day", 999, 300)
        ]
        assert UsageCounter.objects.get(rule_key="llm.tokens.day").reserved == 999  # 고치지 않는다


def test_prune_drops_old_closed_counters_only(hanbit: Tenant) -> None:
    total = Rule("llm.total", limit=100, window="total")
    with _world(hanbit, REQ, TOK, total) as clock:
        service.settle(_reserve(hanbit, Amounts(tokens=10)), Usage(input=10))
        open_one = _reserve(hanbit, Amounts(tokens=10))
        assert service.prune() == 0  # 아직 오늘 창이다
        clock.advance(3 * 24 * 3600)
        assert service.prune() == 0  # 열린 예약이 잡은 카운터라 남는다
        counters = {c.rule_key: c.reserved for c in UsageCounter.objects.all()}
        # 열린 예약이 잡은 카운터와 누적 창은 남는다
        assert counters["llm.tenant.day"] == 1 and counters["llm.tokens.day"] == 10
        assert "llm.total" in counters
        service.release(open_one)
        service.prune()
        assert set(UsageCounter.objects.values_list("rule_key", flat=True)) == {"llm.total"}


def test_tenants_do_not_see_each_others_reservations(hanbit: Tenant, sorae: Tenant) -> None:
    with _world(hanbit, REQ) as clock:
        held = _reserve(hanbit)
        clock.advance(16 * 60)
        with with_tenant(sorae):
            assert service.expire() == reservation.ExpireReport()
            with pytest.raises(NotPermitted):
                service.settle(held, Usage())
            with pytest.raises(NotPermitted):
                service.release(held)
        assert UsageReservation.objects.get().status == "open"
        assert service.expire().expired == 1


def test_a_principal_of_another_tenant_cannot_reserve(hanbit: Tenant, sorae: Tenant) -> None:
    with _world(hanbit, REQ), pytest.raises(NotPermitted):
        service.reserve(principal(sorae), call_type="chat", model=MODEL)


def test_the_expire_and_prune_jobs_are_registered_and_run_the_same_work(hanbit: Tenant) -> None:
    for key, scope in (("usage.expire", "tenant"), ("usage.prune", "tenant")):
        job = registered(key)
        assert job is not None and job.scope == scope
    with _world(hanbit, REQ) as clock:
        _reserve(hanbit)
        clock.advance(16 * 60)
        context = JobContext(key="usage.expire", tenant=hanbit, scheduled_for=NOON, attempt=1)
        assert jobs.expire(context) == "expired=1 skipped=0 failed=0 mismatches=0"
        assert jobs.prune(context) == "pruned=0"


def test_the_commands_sweep_one_tenant_or_all(hanbit: Tenant, sorae: Tenant) -> None:
    for tenant in (hanbit, sorae):
        with _world(tenant, REQ):
            _reserve(tenant)
    later = FixedClock(NOON + timedelta(minutes=16))
    out = StringIO()
    with usage_rules(REQ), use_clock(later):
        call_command("kit_usage", "expire", "--tenant", "hanbit", stdout=out)
        assert out.getvalue().strip() == "hanbit expired=1 skipped=0 failed=0 mismatches=0"
        out = StringIO()
        call_command("kit_usage", "expire", stdout=out)
        assert out.getvalue().splitlines() == [
            "hanbit expired=0 skipped=0 failed=0 mismatches=0",
            "sorae expired=1 skipped=0 failed=0 mismatches=0",
        ]
        out = StringIO()
        call_command("kit_usage", "prune", stdout=out)
        assert out.getvalue().splitlines() == ["hanbit pruned=0", "sorae pruned=0"]
