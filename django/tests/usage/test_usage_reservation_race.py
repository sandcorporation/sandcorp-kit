"""예약 경합 — 동시 예약이 한도를 넘지 못함, 정산·만료·해제가 한 예약을 두고 다툼, 교착.

SQLite 는 행 잠금이 없어 건너뛴다(PostgreSQL·MySQL 칸에서 돈다). 맨 위 호출자가 하듯 `Transient` 면
처음부터 다시 하는 시험(`_retrying`)은 일을 다시 부르므로, 본문은 **성공한 호출 뒤에만** 결과를
남긴다. 교착 시험만 재시도 없이 모듈이 올린 `Transient` 를 그대로 본다.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator, Sequence
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest
from django.db import connection, transaction
from django.db.models import F

from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import Transient
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.usage import service
from sandcorp_kit.usage.errors import UsageLimitExceeded
from sandcorp_kit.usage.models import UsageBucket, UsageCounter, UsageReservation
from sandcorp_kit.usage.rules import Rule
from sandcorp_kit.usage.values import Amounts, Reservation, Usage
from tests.usage_helpers import NOON, principal, usage_rules

pytestmark = pytest.mark.django_db(transaction=True)

WAIT = 20
MODEL = "fake:demo-small"
LATER = NOON + timedelta(minutes=16)


@pytest.fixture
def hanbit() -> Iterator[Tenant]:
    if connection.vendor == "sqlite":
        pytest.skip("SQLite 는 행 잠금이 없다")
    yield Tenant.objects.create(slug="hanbit", name="한빛")


def _run(
    tenant: Tenant, works: Sequence[Callable[[], object]], *, at: Any = NOON, retry: bool = True
) -> list[Any]:
    """`works` 를 스레드 하나씩에 두고 장벽에서 한꺼번에 푼다 — 결과(또는 예외) 목록."""
    start = threading.Barrier(len(works))
    results: list[Any] = [None] * len(works)

    def body(index: int) -> None:
        try:
            with use_clock(FixedClock(at)), with_tenant(tenant):
                start.wait(WAIT)
                for _ in range(20 if retry else 1):
                    try:
                        works[index]()
                    except Transient:
                        if not retry:
                            raise
                        continue
                    return
                raise AssertionError("계속 Transient")
        except BaseException as error:
            results[index] = error
        finally:
            connection.close()

    threads = [threading.Thread(target=body, args=(i,)) for i in range(len(works))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(WAIT)
    assert not any(thread.is_alive() for thread in threads)
    return results


def _reserve(tenant: Tenant, amounts: Amounts) -> Reservation:
    return service.reserve(principal(tenant), call_type="chat", model=MODEL, amounts=amounts)


def _counters() -> dict[str, tuple[int, int]]:
    return {c.rule_key: (c.used, c.reserved) for c in UsageCounter.objects.order_by("rule_key")}


def test_ten_concurrent_reservations_just_below_the_limit_never_overshoot(hanbit: Tenant) -> None:
    tokens = Rule("llm.tokens.day", limit=1000, measure="tokens")
    outcomes: list[str] = []
    lock = threading.Lock()

    def reserve() -> None:
        try:
            _reserve(hanbit, Amounts(tokens=100))
            verdict = "pass"
        except UsageLimitExceeded:
            verdict = "block"
        with lock:  # 성공한 호출(통과·거절) 뒤에만 남긴다 — `Transient` 로 다시 와도 한 번이다
            outcomes.append(verdict)

    with usage_rules(tokens), use_clock(FixedClock(NOON)), with_tenant(hanbit):
        held = _reserve(hanbit, Amounts(tokens=700))
        service.settle(held, Usage(input=700))  # used 700 — 한도 1000 의 직전
        results = _run(hanbit, [reserve] * 10)
        assert [r for r in results if r is not None] == []
        assert (outcomes.count("pass"), outcomes.count("block")) == (3, 7)
        assert _counters() == {"llm.tokens.day": (700, 300)}  # used + reserved == 한도
        assert UsageReservation.objects.filter(status="open").count() == 3


def test_concurrent_reservations_on_two_counters_leave_both_exact(hanbit: Tenant) -> None:
    wide = Rule("a.tenant.day", limit=7)
    narrow = Rule("b.tenant.month", limit=4, window="month")
    outcomes: list[str] = []
    lock = threading.Lock()

    def reserve() -> None:
        try:
            _reserve(hanbit, Amounts())
            verdict = "pass"
        except UsageLimitExceeded:
            verdict = "block"
        with lock:
            outcomes.append(verdict)

    with usage_rules(wide, narrow), use_clock(FixedClock(NOON)), with_tenant(hanbit):
        results = _run(hanbit, [reserve] * 10)
        assert [r for r in results if r is not None] == []
        assert outcomes.count("pass") == 4
        assert _counters() == {"a.tenant.day": (0, 4), "b.tenant.month": (0, 4)}


def test_ten_concurrent_settles_of_one_reservation_count_once(hanbit: Tenant) -> None:
    tokens = Rule("llm.tokens.day", limit=1000, measure="tokens")
    wins: list[bool] = []
    lock = threading.Lock()

    with usage_rules(tokens), use_clock(FixedClock(NOON)), with_tenant(hanbit):
        held = _reserve(hanbit, Amounts(tokens=300))

        def settle() -> None:
            won = service.settle(held, Usage(input=40, output=10))
            with lock:
                wins.append(won)

        results = _run(hanbit, [settle] * 10)
        assert [r for r in results if r is not None] == []
        assert sorted(wins) == [False] * 9 + [True]
        assert _counters() == {"llm.tokens.day": (50, 0)}
        assert UsageBucket.objects.get().requests == 1


@pytest.mark.parametrize("closer", ["release", "settle"])
def test_expire_and_another_closer_race_for_one_reservation_and_exactly_one_wins(
    hanbit: Tenant, closer: str
) -> None:
    tokens = Rule("llm.tokens.day", limit=1000, measure="tokens")
    seen: dict[str, Any] = {}

    with usage_rules(tokens), use_clock(FixedClock(NOON)), with_tenant(hanbit):
        held = _reserve(hanbit, Amounts(tokens=300))

        def expire() -> None:
            seen["expire"] = service.expire().expired

        def close() -> None:
            if closer == "settle":
                seen["close"] = service.settle(held, Usage(input=40, output=10))
            else:
                seen["close"] = service.release(held)

        results = _run(hanbit, [expire, close], at=LATER)
        assert [r for r in results if r is not None] == []
        row = UsageReservation.objects.get()
        if seen["expire"] == 1:
            assert (row.status, seen["close"]) == ("expired", False)
            assert _counters() == {"llm.tokens.day": (300, 0)}
            assert UsageBucket.objects.get().estimated_cost_usd == Decimal(0)  # 단가 0 의 상한
        else:
            assert seen["close"] is True and row.status == closer + "d"
            assert _counters() == {"llm.tokens.day": (50 if closer == "settle" else 0, 0)}


def test_opposite_lock_orders_deadlock_into_a_transient_and_the_winner_commits(
    hanbit: Tenant,
) -> None:
    """A 는 `a` 를 B 는 `b` 를 먼저 잠근 채 둘 다 예약한다(예약은 `a` → `b` 순) — 교착의 한쪽은
    `Transient` 로 올라오고(모듈 안 재시도 없음) 다른 쪽은 끝까지 간다."""
    first = Rule("a.tenant.day", limit=100)
    second = Rule("b.tenant.day", limit=100)
    both = threading.Barrier(2)

    def holder(rule_key: str) -> Callable[[], None]:
        def work() -> None:
            with transaction.atomic():
                UsageCounter.objects.filter(rule_key=rule_key).update(used=F("used") + 0)
                both.wait(WAIT)  # 둘 다 자기 카운터를 쥔 채로
                _reserve(hanbit, Amounts())

        return work

    with usage_rules(first, second), use_clock(FixedClock(NOON)), with_tenant(hanbit):
        service.release(_reserve(hanbit, Amounts()))  # 두 카운터 행을 미리 만든다
        results = _run(hanbit, [holder("a.tenant.day"), holder("b.tenant.day")], retry=False)
        assert sorted(type(r).__name__ for r in results) == ["NoneType", "Transient"]
        assert _counters() == {"a.tenant.day": (0, 1), "b.tenant.day": (0, 1)}
        assert UsageReservation.objects.filter(status="open").count() == 1


def test_record_and_settle_overlap_without_deadlock(hanbit: Tenant) -> None:
    """`record` 와 `settle` 이 같은 카운터·같은 버킷 행(이미 있는 행)을 두고 결정적으로 겹친다 —
    둘 다 카운터 → 버킷 순서라 교착이 없다. 장벽: `settle` 이 카운터를 쥔 채 버킷으로 가기 직전,
    `record` 가 카운터(옛 순서라면 이미 쥔 버킷 뒤)로 가기 직전에 만난다."""
    from unittest.mock import patch

    from sandcorp_kit.usage import counters, reservation

    rule = Rule("llm.tokens.day", limit=1000, measure="tokens")
    meet = threading.Barrier(2)
    real_bucket, real_observe = reservation._settle_bucket, counters.observe

    def settle_bucket(*args: Any, **kwargs: Any) -> Any:
        meet.wait(WAIT)
        return real_bucket(*args, **kwargs)

    def observe(*args: Any, **kwargs: Any) -> Any:
        meet.wait(WAIT)
        return real_observe(*args, **kwargs)

    def record() -> None:
        service.record(principal(hanbit), call_type="chat", model=MODEL, usage=Usage(input=5))

    with usage_rules(rule), use_clock(FixedClock(NOON)), with_tenant(hanbit):
        service.record(principal(hanbit), call_type="chat", model=MODEL, usage=Usage(input=1))
        held = _reserve(hanbit, Amounts(tokens=100))
        with (
            patch.object(reservation, "_settle_bucket", settle_bucket),
            patch.object(counters, "observe", observe),
        ):
            results = _run(
                hanbit,
                [lambda: service.settle(held, Usage(input=40)), record],
                retry=False,
            )
        assert results == [None, None]
        assert _counters() == {"llm.tokens.day": (46, 0)}
        bucket = UsageBucket.objects.get()
        assert (bucket.requests, bucket.input_tokens) == (3, 46)
