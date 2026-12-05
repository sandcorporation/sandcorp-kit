"""경합 — 동시 `record` 의 합, 동시 소비가 한도를 넘지 못함, 첫 INSERT 경합.

SQLite 는 행 잠금이 없어 건너뛴다(PostgreSQL·MySQL 칸에서 돈다).
교착·잠금 시간 초과는 모듈 안에서 다시 하지 않고 `Transient` 로 올라오므로, 맨 위 호출자가
하듯 `Transient` 면 처음부터 다시 한다(`_retrying`).
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from typing import Any

import pytest
from django.db import connection

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import Transient
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.usage import add as add_module
from sandcorp_kit.usage import counters, limits, service
from sandcorp_kit.usage.errors import LimitConflict, UsageLimitExceeded
from sandcorp_kit.usage.models import UsageBucket, UsageCounter, UsageLimit
from sandcorp_kit.usage.rules import ENTRY_HTTP, Rule
from sandcorp_kit.usage.signals import limit_warned
from tests.usage_helpers import NOON, principal, usage_rules

pytestmark = pytest.mark.django_db(transaction=True)

WAIT = 20
THREADS = 20


@pytest.fixture
def hanbit() -> Iterator[Tenant]:
    if connection.vendor == "sqlite":
        pytest.skip("SQLite 는 행 잠금이 없다")
    yield Tenant.objects.create(slug="hanbit", name="한빛")


def _retrying(call: Callable[[], object]) -> None:
    """맨 위 호출자의 몫 — 교착·잠금 시간 초과(`Transient`)면 처음부터 다시 한다."""
    for _ in range(20):
        try:
            call()
        except Transient:
            continue
        return
    raise AssertionError("계속 Transient")


def _parallel(tenant: Tenant, work: Callable[[], object], count: int = THREADS) -> list[Any]:
    """`count` 개 스레드가 같은 시각에 `work` 를 한 번씩 — 결과(또는 예외) 목록."""
    start = threading.Barrier(count)
    results: list[Any] = [None] * count

    def run(index: int) -> None:
        try:
            with use_clock(FixedClock(NOON)), with_tenant(tenant):
                start.wait(WAIT)
                _retrying(work)
        except BaseException as error:
            results[index] = error
        finally:
            connection.close()

    threads = [threading.Thread(target=run, args=(i,)) for i in range(count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(WAIT)
    assert not any(thread.is_alive() for thread in threads)
    return results


def test_twenty_concurrent_records_sum_to_twenty_on_a_new_key(hanbit: Tenant) -> None:
    """행이 아직 없는 키에 동시에 — 갱신 → 삽입 → 갱신 이 합을 지킨다."""
    who = principal(hanbit)
    results = _parallel(
        hanbit,
        lambda: service.record(who, call_type="chat", provider="fake", model="demo-small"),
    )
    assert [r for r in results if r is not None] == []
    with with_tenant(hanbit):
        bucket = UsageBucket.objects.get()
    assert bucket.requests == THREADS


def test_twenty_concurrent_records_sum_to_twenty_on_an_existing_key(hanbit: Tenant) -> None:
    who = principal(hanbit)
    with use_clock(FixedClock(NOON)), with_tenant(hanbit):
        service.record(who, call_type="chat", provider="fake", model="demo-small")
    results = _parallel(
        hanbit,
        lambda: service.record(who, call_type="chat", provider="fake", model="demo-small"),
    )
    assert [r for r in results if r is not None] == []
    with with_tenant(hanbit):
        assert UsageBucket.objects.get().requests == THREADS + 1


def test_first_insert_race_is_resolved_by_the_unique_key(
    hanbit: Tenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    """둘 다 「행이 없다」를 본 채 INSERT 로 간다 — 진 쪽은 유일 위반을 받고 갱신으로 돌아선다."""
    arrived = threading.Barrier(2)
    waited: set[int] = set()  # 스레드마다 한 번만 기다린다(`Transient` 로 다시 오면 건너뜀)
    real = add_module._insert

    def after_both_missed(*args: Any) -> bool:
        if threading.get_ident() not in waited:
            waited.add(threading.get_ident())
            arrived.wait(WAIT)
        return real(*args)

    monkeypatch.setattr(add_module, "_insert", after_both_missed)
    who = principal(hanbit)
    results = _parallel(
        hanbit,
        lambda: service.record(who, call_type="chat", provider="fake", model="demo-small"),
        count=2,
    )
    assert [r for r in results if r is not None] == []
    with with_tenant(hanbit):
        assert UsageBucket.objects.get().requests == 2


def test_concurrent_consumes_never_exceed_the_limit(hanbit: Tenant) -> None:
    limit = 7
    rule = Rule("chat.tenant.day", limit=limit, entry="http", call_types=("chat",))
    outcomes: list[str] = []
    lock = threading.Lock()

    def consume() -> None:
        try:
            counters.consume(ENTRY_HTTP, "chat")
            verdict = "pass"
        except UsageLimitExceeded:
            verdict = "block"
        with lock:
            outcomes.append(verdict)

    with usage_rules(rule):
        results = _parallel(hanbit, consume)
        with with_tenant(hanbit):
            used = UsageCounter.objects.get().used
    assert [r for r in results if r is not None] == []
    assert (outcomes.count("pass"), outcomes.count("block")) == (limit, THREADS - limit)
    assert used == limit


def test_concurrent_multi_counter_consumes_roll_back_as_a_whole(hanbit: Tenant) -> None:
    """두 카운터(한도 7·5)를 한 호출에서 올린다 — 5 번째 뒤의 시도는 앞 카운터를 올렸다가 되돌린다.
    통과 5 건이면 두 카운터 모두 정확히 5 다(한쪽만 오른 시도가 남지 않는다)."""
    wide = Rule("a.tenant.day", limit=7, entry="http")
    narrow = Rule("b.tenant.month", limit=5, window="month", entry="http")
    outcomes: list[str] = []
    lock = threading.Lock()

    def consume() -> None:
        try:
            counters.consume(ENTRY_HTTP, "chat")
            verdict = "pass"
        except UsageLimitExceeded:
            verdict = "block"
        with lock:
            outcomes.append(verdict)

    with usage_rules(wide, narrow):
        results = _parallel(hanbit, consume)
        with with_tenant(hanbit):
            used = {c.rule_key: c.used for c in UsageCounter.objects.all()}
    assert [r for r in results if r is not None] == []
    assert (outcomes.count("pass"), outcomes.count("block")) == (5, THREADS - 5)
    assert used == {"a.tenant.day": 5, "b.tenant.month": 5}


def _admin(tenant: Tenant) -> Principal:
    return Principal(
        iss="kit:session",
        sub="admin",
        kind="user",
        via="web",
        user_id="admin",
        tenant_id=tenant.pk,
        scopes=frozenset({"usage.manage"}),
    )


def test_concurrent_first_set_limit_makes_one_row_and_one_audit_per_change(
    hanbit: Tenant,
) -> None:
    """행이 아직 없는 규칙에 값이 다른 쓰기가 동시에 — 행은 하나, 판은 쓰기 수, 감사도 그만큼."""
    rule = Rule("chat.tenant.day", limit=2, entry="http")
    who = _admin(hanbit)
    counter = iter(range(10, 10 + THREADS))
    values: dict[int, int] = {}
    lock = threading.Lock()

    def write() -> None:
        with lock:  # 교착으로 다시 불려도 스레드마다 값은 하나
            me = threading.get_ident()
            if me not in values:
                values[me] = next(counter)
            value = values[me]
        limits.set_limit(who, "chat.tenant.day", limit=value, reason="경합")

    with usage_rules(rule):
        results = _parallel(hanbit, write)
        with with_tenant(hanbit):
            row = UsageLimit.objects.get()
            audits = AuditEvent.objects.filter(action=limits.ACTION).count()
    assert [r for r in results if r is not None] == []
    assert (row.version, audits) == (THREADS, THREADS)


def test_concurrent_first_set_limit_with_version_zero_lets_exactly_one_through(
    hanbit: Tenant,
) -> None:
    rule = Rule("chat.tenant.day", limit=2, entry="http")
    who = _admin(hanbit)
    counter = iter(range(10, 10 + THREADS))
    values: dict[int, int] = {}
    lock = threading.Lock()

    def write() -> None:
        with lock:  # 교착으로 다시 불려도 스레드마다 값은 하나
            me = threading.get_ident()
            if me not in values:
                values[me] = next(counter)
            value = values[me]
        limits.set_limit(who, "chat.tenant.day", limit=value, reason="경합", version=0)

    with usage_rules(rule):
        results = _parallel(hanbit, write)
        with with_tenant(hanbit):
            row = UsageLimit.objects.get()
    assert [r for r in results if r is None] != []
    assert all(r is None or isinstance(r, LimitConflict) for r in results)
    assert sum(r is None for r in results) == 1 and row.version == 1


def test_concurrent_soft_consumes_alert_exactly_once(hanbit: Tenant) -> None:
    soft = Rule("chat.tenant.day", limit=3, entry="http", mode="soft")
    seen: list[str] = []
    lock = threading.Lock()

    def receiver(sender: object, **kwargs: Any) -> None:
        with lock:
            seen.append(kwargs["rule"])

    limit_warned.connect(receiver)
    try:
        with usage_rules(soft):
            results = _parallel(hanbit, lambda: counters.consume(ENTRY_HTTP, "chat"))
            with with_tenant(hanbit):
                used = UsageCounter.objects.get().used
    finally:
        limit_warned.disconnect(receiver)
    assert [r for r in results if r is not None] == []
    assert (used, seen) == (THREADS, ["chat.tenant.day"])
