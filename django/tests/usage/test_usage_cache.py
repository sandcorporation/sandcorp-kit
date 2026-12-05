"""캐시 길(`REQUESTS_BACKEND="cache"`) — 분 창 요청 수를 `KitCache` 로 센다."""

from __future__ import annotations

import logging
from typing import Any

import pytest

from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.state import kit_cache
from sandcorp_kit.usage import counters, service
from sandcorp_kit.usage.errors import UsageLimitExceeded, UsageUnavailable
from sandcorp_kit.usage.models import UsageCounter, UsageReservation
from sandcorp_kit.usage.rules import ENTRY_HTTP, Rule
from sandcorp_kit.usage.signals import limit_warned
from sandcorp_kit.usage.values import Amounts
from tests.usage_helpers import CACHE, NOON, principal, shared_cache, usage_rules

pytestmark = pytest.mark.django_db

MINUTE = f"m{int(NOON.timestamp()) // 60}"
HARD = Rule("chat.tenant.minute", limit=2, window="minute", entry="http")
SOFT = Rule("chat.soft.minute", limit=2, window="minute", entry="http", mode="soft")
DAY = Rule("chat.tenant.day", limit=5, entry="http")


@pytest.fixture
def hanbit() -> Tenant:
    return Tenant.objects.create(slug="hanbit", name="한빛")


def _key(tenant: Tenant, rule: Rule) -> str:
    return f"usage:{tenant.pk}:{rule.key}:-:{MINUTE}"


def _db_used() -> dict[str, int]:
    return {c.rule_key: c.used for c in UsageCounter.objects.all()}


def test_minute_rule_is_counted_in_the_cache_and_never_touches_the_db(hanbit: Tenant) -> None:
    with usage_rules(HARD, config=CACHE), shared_cache(), with_tenant(hanbit):
        with use_clock(FixedClock(NOON)):
            counters.consume(ENTRY_HTTP, "chat")
            counters.consume(ENTRY_HTTP, "chat")
            with pytest.raises(UsageLimitExceeded) as raised:
                counters.consume(ENTRY_HTTP, "chat")
        assert raised.value.headers() == {"Retry-After": "60"}
        assert UsageCounter.objects.count() == 0
        assert kit_cache().get(_key(hanbit, HARD)) is not None


def test_rejected_attempts_are_counted_on_the_cache_path(hanbit: Tenant) -> None:
    with usage_rules(HARD, config=CACHE), shared_cache(), with_tenant(hanbit):
        with use_clock(FixedClock(NOON)):
            counters.consume(ENTRY_HTTP, "chat")
            counters.consume(ENTRY_HTTP, "chat")
            for _ in range(3):
                with pytest.raises(UsageLimitExceeded):
                    counters.consume(ENTRY_HTTP, "chat")
        assert int(kit_cache().get(_key(hanbit, HARD)) or 0) == 5  # 2 통과 + 3 거절


def test_next_minute_starts_a_new_cache_key(hanbit: Tenant) -> None:
    from datetime import timedelta

    with usage_rules(HARD, config=CACHE), shared_cache(), with_tenant(hanbit):
        with use_clock(FixedClock(NOON)):
            for _ in range(2):
                counters.consume(ENTRY_HTTP, "chat")
        with use_clock(FixedClock(NOON + timedelta(minutes=1))):
            counters.consume(ENTRY_HTTP, "chat")


def test_day_rules_stay_on_the_db_when_the_backend_is_cache(hanbit: Tenant) -> None:
    with usage_rules(DAY, config=CACHE), shared_cache(), with_tenant(hanbit):
        with use_clock(FixedClock(NOON)):
            counters.consume(ENTRY_HTTP, "chat")
        assert _db_used() == {"chat.tenant.day": 1}


def test_cache_error_closes_a_hard_rule_with_503_and_retry_after_1(hanbit: Tenant) -> None:
    with usage_rules(HARD, config=CACHE), shared_cache(broken=True), with_tenant(hanbit):
        with use_clock(FixedClock(NOON)), pytest.raises(UsageUnavailable) as raised:
            counters.consume(ENTRY_HTTP, "chat")
        assert raised.value.status == 503 and raised.value.code == "usage_unavailable"
        assert raised.value.headers() == {"Retry-After": "1"}
        assert UsageCounter.objects.count() == 0  # DB 로 대신 세지 않는다


def test_cache_error_rolls_back_the_db_counters_raised_in_the_same_call(hanbit: Tenant) -> None:
    with usage_rules(DAY, HARD, config=CACHE), shared_cache(broken=True), with_tenant(hanbit):
        with use_clock(FixedClock(NOON)), pytest.raises(UsageUnavailable):
            counters.consume(ENTRY_HTTP, "chat")
        assert UsageCounter.objects.count() == 0  # DB 쪽 day 카운터도 롤백


def test_cache_error_passes_a_soft_rule_and_logs(
    hanbit: Tenant, caplog: pytest.LogCaptureFixture
) -> None:
    with usage_rules(SOFT, config=CACHE), shared_cache(broken=True), with_tenant(hanbit):
        with use_clock(FixedClock(NOON)), caplog.at_level(logging.ERROR, "sandcorp_kit.ops"):
            counters.consume(ENTRY_HTTP, "chat")
        assert UsageCounter.objects.count() == 0
    assert "chat.soft.minute" in caplog.text


def test_cache_error_on_check_closes_hard_and_passes_soft(hanbit: Tenant) -> None:
    hard = Rule("llm.tenant.minute", limit=1, window="minute", entry="call")
    soft = Rule("llm.soft.minute", limit=1, window="minute", entry="call", mode="soft")
    who = principal(hanbit)
    with (
        usage_rules(soft, config=CACHE),
        shared_cache(broken=True),
        with_tenant(hanbit),
        use_clock(FixedClock(NOON)),
    ):
        service.check(who, call_type="chat")
    with (
        usage_rules(hard, config=CACHE),
        shared_cache(broken=True),
        with_tenant(hanbit),
        use_clock(FixedClock(NOON)),
        pytest.raises(UsageUnavailable),
    ):
        service.check(who, call_type="chat")


def test_record_on_the_cache_path_swallows_cache_errors(hanbit: Tenant) -> None:
    rule = Rule("llm.tenant.minute", limit=1, window="minute", entry="call")
    with (
        usage_rules(rule, config=CACHE),
        shared_cache(broken=True),
        with_tenant(hanbit),
        use_clock(FixedClock(NOON)),
    ):
        service.record(principal(hanbit), call_type="chat", provider="fake", model="m")


def test_soft_rule_never_429s_and_alerts_once_per_window(hanbit: Tenant) -> None:
    seen: list[dict[str, Any]] = []

    def receiver(sender: object, **kwargs: Any) -> None:
        seen.append(kwargs)

    limit_warned.connect(receiver)
    try:
        with (
            usage_rules(SOFT, config=CACHE),
            shared_cache(),
            with_tenant(hanbit),
            use_clock(FixedClock(NOON)),
        ):
            for _ in range(6):
                counters.consume(ENTRY_HTTP, "chat")  # 한도 2 — 429 없음
    finally:
        limit_warned.disconnect(receiver)
    assert len(seen) == 1
    assert seen[0]["rule"] == "chat.soft.minute" and seen[0]["window_key"] == MINUTE


def test_soft_alert_comes_again_in_the_next_window(hanbit: Tenant) -> None:
    from datetime import timedelta

    seen: list[str] = []

    def receiver(sender: object, **kwargs: Any) -> None:
        seen.append(kwargs["window_key"])

    limit_warned.connect(receiver)
    try:
        with usage_rules(SOFT, config=CACHE), shared_cache(), with_tenant(hanbit):
            for minute in (0, 1):
                with use_clock(FixedClock(NOON + timedelta(minutes=minute))):
                    for _ in range(4):
                        counters.consume(ENTRY_HTTP, "chat")
    finally:
        limit_warned.disconnect(receiver)
    assert len(seen) == 2 and seen[0] != seen[1]


def test_a_failing_alert_receiver_does_not_block_the_call(hanbit: Tenant) -> None:
    def broken(sender: object, **kwargs: Any) -> None:
        raise RuntimeError("receiver down")

    limit_warned.connect(broken)
    try:
        with (
            usage_rules(SOFT, config=CACHE),
            shared_cache(),
            with_tenant(hanbit),
            use_clock(FixedClock(NOON)),
        ):
            for _ in range(4):
                counters.consume(ENTRY_HTTP, "chat")
    finally:
        limit_warned.disconnect(broken)


def test_hard_and_day_rules_in_one_call_roll_the_db_back_when_the_cache_rejects(
    hanbit: Tenant,
) -> None:
    with usage_rules(DAY, HARD, config=CACHE), shared_cache(), with_tenant(hanbit):
        with use_clock(FixedClock(NOON)):
            counters.consume(ENTRY_HTTP, "chat")
            counters.consume(ENTRY_HTTP, "chat")
            with pytest.raises(UsageLimitExceeded):
                counters.consume(ENTRY_HTTP, "chat")
        assert _db_used() == {"chat.tenant.day": 2}  # 거절된 시도의 day 는 롤백
        assert int(kit_cache().get(_key(hanbit, HARD)) or 0) == 3  # 캐시는 거절도 센다


CALL_MINUTE = Rule("llm.req.minute", limit=2, window="minute", entry="call")


def _call_key(tenant: Tenant) -> str:
    return f"usage:{tenant.pk}:{CALL_MINUTE.key}:-:{MINUTE}"


def _reserve(tenant: Tenant, requests: int) -> Any:
    return service.reserve(
        principal(tenant),
        call_type="chat",
        model="fake:demo-small",
        amounts=Amounts(requests=requests),
    )


def test_cache_path_reserve_holds_the_requested_amount_not_one(hanbit: Tenant) -> None:
    """한도 2 에 requests=10 예약은 통과하지 못한다 — 캐시 길도 `check` 처럼 amount 만큼 센다."""
    with usage_rules(CALL_MINUTE, config=CACHE), shared_cache(), with_tenant(hanbit):
        with use_clock(FixedClock(NOON)):
            with pytest.raises(UsageLimitExceeded):
                service.check(
                    principal(hanbit),
                    call_type="chat",
                    model="fake:demo-small",
                    amounts=Amounts(requests=10),
                )
            with pytest.raises(UsageLimitExceeded):
                _reserve(hanbit, 10)
        assert UsageReservation.objects.count() == 0
        assert int(kit_cache().get(_call_key(hanbit)) or 0) == 0  # 거절된 예약은 되돌린다


def test_cache_path_reserved_sum_never_passes_the_limit(hanbit: Tenant) -> None:
    with usage_rules(CALL_MINUTE, config=CACHE), shared_cache(), with_tenant(hanbit):
        with use_clock(FixedClock(NOON)):
            _reserve(hanbit, 1)
            with pytest.raises(UsageLimitExceeded):
                _reserve(hanbit, 2)  # 1 + 2 > 2
            assert int(kit_cache().get(_call_key(hanbit)) or 0) == 1
            _reserve(hanbit, 1)
            with pytest.raises(UsageLimitExceeded):
                _reserve(hanbit, 1)
        assert int(kit_cache().get(_call_key(hanbit)) or 0) == 2


class _EvictingCache:
    """첫 쓰기 한 번 뒤에 키를 지우고 다른 호출을 끼운다 — 캐시 키 소실(eviction)과 겹친 호출."""

    def __init__(self, inner: Any, key: str, between: Any) -> None:
        self._inner, self._key, self._between = inner, key, between

    def __getattr__(self, name: str) -> Any:
        attr = getattr(self._inner, name)
        if name not in ("incr", "incr_within"):
            return attr

        def write(*args: Any, **kwargs: Any) -> Any:
            result = attr(*args, **kwargs)
            between, self._between = self._between, None
            if between is not None:
                self._inner.delete(self._key)  # 이 쓰기 직후 키가 사라지고
                between()  # 다른 호출이 새 키에 센다
            return result

        return write


def test_a_rejected_reserve_cannot_push_a_regenerated_counter_below_zero(hanbit: Tenant) -> None:
    """한도 2·기존 2: A(3) 거절 직후 키 소실 → B(2) 가 새 키에 승인 → A 의 뒷정리가 B 의 카운터에서
    빼면 음수가 되어 C(3) 이 통과한다. 거절은 아무것도 쓰지 않으니 B+C 는 한도를 넘지 못한다."""
    from unittest.mock import patch

    outcome: dict[str, bool] = {}

    def attempt(name: str, requests: int) -> None:
        try:
            _reserve(hanbit, requests)
            outcome[name] = True
        except UsageLimitExceeded:
            outcome[name] = False

    with usage_rules(CALL_MINUTE, config=CACHE), shared_cache(), with_tenant(hanbit):
        with use_clock(FixedClock(NOON)):
            _reserve(hanbit, 2)  # 기존 2 — 한도까지 찼다
            key = _call_key(hanbit)
            evicting = _EvictingCache(kit_cache(), key, lambda: attempt("B", 2))
            with patch("sandcorp_kit.usage.cachepath.kit_cache", lambda: evicting):
                attempt("A", 3)
                attempt("C", 3)
        assert outcome == {"A": False, "B": True, "C": False}
        assert int(kit_cache().get(key) or 0) == 2  # B 의 2 만 — 0 아래도, 한도 위도 아니다
