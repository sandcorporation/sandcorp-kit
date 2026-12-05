"""범위(`tenant`·`subject`·`call_type`·`model`·`key:<이름>`)·창(분·일·월·누적)·모드 soft(DB 길)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.usage import counters, service
from sandcorp_kit.usage.errors import LimitKeyMissing, UsageLimitExceeded
from sandcorp_kit.usage.models import UsageCounter
from sandcorp_kit.usage.rules import ENTRY_CALL, ENTRY_HTTP, Rule
from tests.usage_helpers import NOON, principal, usage_rules

pytestmark = pytest.mark.django_db


@pytest.fixture
def hanbit() -> Tenant:
    return Tenant.objects.create(slug="hanbit", name="한빛")


def _used(**filters: object) -> dict[tuple[str, str], int]:
    return {(c.rule_key, c.scope_key): c.used for c in UsageCounter.objects.filter(**filters)}


def _http(rule: Rule, *, subject: str = "", **keys: str) -> None:
    counters.consume(ENTRY_HTTP, "chat", subject=subject, keys=keys)


# --- 범위 -------------------------------------------------------------------------------


def test_subject_scope_counts_each_subject_separately(hanbit: Tenant) -> None:
    rule = Rule("chat.subject.day", limit=1, scope="subject", entry="http")
    with usage_rules(rule), with_tenant(hanbit), use_clock(FixedClock(NOON)):
        _http(rule, subject="user:1")
        _http(rule, subject="user:2")  # 다른 주체는 따로
        with pytest.raises(UsageLimitExceeded):
            _http(rule, subject="user:1")
        _http(rule)  # 주체 없음도 하나의 카운터(`-`)
        with pytest.raises(UsageLimitExceeded):
            _http(rule)
        assert _used() == {
            ("chat.subject.day", "user:1"): 1,
            ("chat.subject.day", "user:2"): 1,
            ("chat.subject.day", "-"): 1,
        }


def test_call_type_scope_counts_each_call_type_separately(hanbit: Tenant) -> None:
    rule = Rule("any.call_type.day", limit=1, scope="call_type", entry="http")
    with usage_rules(rule), with_tenant(hanbit), use_clock(FixedClock(NOON)):
        counters.consume(ENTRY_HTTP, "chat")
        counters.consume(ENTRY_HTTP, "summary")  # 다른 call_type 은 서로 안 막는다
        with pytest.raises(UsageLimitExceeded):
            counters.consume(ENTRY_HTTP, "chat")
        assert _used() == {("any.call_type.day", "chat"): 1, ("any.call_type.day", "summary"): 1}


def test_model_scope_counts_each_model_separately_on_the_call_entry(hanbit: Tenant) -> None:
    rule = Rule("llm.model.day", limit=1, scope="model", entry="call")
    who = principal(hanbit)
    with usage_rules(rule), with_tenant(hanbit), use_clock(FixedClock(NOON)):
        service.record(who, call_type="chat", provider="fake", model="a")
        service.record(who, call_type="chat", provider="fake", model="b")
        service.record(who, call_type="chat", provider="fake", model="a")  # 관측 — 막지 않는다
        assert _used() == {("llm.model.day", "fake:a"): 2, ("llm.model.day", "fake:b"): 1}
        with pytest.raises(UsageLimitExceeded):
            service.check(who, call_type="chat", model="fake:a")
        service.check(who, call_type="chat", model="fake:c")


def test_subject_scope_on_the_call_entry_uses_the_recorded_subject(hanbit: Tenant) -> None:
    rule = Rule("llm.subject.day", limit=1, scope="subject", entry="call")
    who = principal(hanbit)
    with usage_rules(rule), with_tenant(hanbit), use_clock(FixedClock(NOON)):
        service.record(who, call_type="chat", provider="fake", model="a", subject="user:1")
        with pytest.raises(UsageLimitExceeded):
            service.check(who, call_type="chat", subject="user:1")
        service.check(who, call_type="chat", subject="user:2")


def test_key_scope_counts_each_key_value_and_rejects_a_missing_key(hanbit: Tenant) -> None:
    rule = Rule("chat.visitor.minute", limit=1, scope="key:visitor", window="minute", entry="http")
    with usage_rules(rule), with_tenant(hanbit), use_clock(FixedClock(NOON)):
        _http(rule, visitor="a")
        _http(rule, visitor="b")
        with pytest.raises(UsageLimitExceeded):
            _http(rule, visitor="a")
        with pytest.raises(LimitKeyMissing) as raised:  # 빠뜨려서 한도를 피하지 못한다
            _http(rule)
        assert raised.value.status == 400 and raised.value.extra == {"rule": "chat.visitor.minute"}
        with pytest.raises(LimitKeyMissing):
            _http(rule, other="x")  # 다른 이름의 키는 그 키가 아니다
        assert sorted(_used()) == [("chat.visitor.minute", "a"), ("chat.visitor.minute", "b")]


def test_missing_key_is_checked_before_any_counter_is_raised(hanbit: Tenant) -> None:
    tenant_rule = Rule("a.tenant.day", limit=5, entry="http")
    key_rule = Rule("b.visitor.day", limit=5, scope="key:visitor", entry="http")
    with usage_rules(tenant_rule, key_rule), with_tenant(hanbit), use_clock(FixedClock(NOON)):
        with pytest.raises(LimitKeyMissing):
            counters.consume(ENTRY_HTTP, "chat")
        assert _used() == {}


def test_soft_rule_with_a_missing_key_is_skipped(hanbit: Tenant) -> None:
    rule = Rule("b.visitor.day", limit=0, scope="key:visitor", entry="http", mode="soft")
    with usage_rules(rule), with_tenant(hanbit), use_clock(FixedClock(NOON)):
        counters.consume(ENTRY_HTTP, "chat")  # 건너뛴다 — 던지지 않는다
        assert _used() == {}


def test_long_key_values_are_shortened_to_fit_the_column(hanbit: Tenant) -> None:
    rule = Rule("chat.visitor.minute", limit=1, scope="key:visitor", window="minute", entry="http")
    long = "x" * 500
    with usage_rules(rule), with_tenant(hanbit), use_clock(FixedClock(NOON)):
        _http(rule, visitor=long)
        with pytest.raises(UsageLimitExceeded):
            _http(rule, visitor=long)  # 같은 값은 같은 키
        [(_, key)] = _used()
        assert len(key) <= 200 and long not in key


def test_call_types_and_models_globs_narrow_what_a_rule_counts(hanbit: Tenant) -> None:
    rule = Rule("ai.tenant.day", limit=1, call_types=("ai.*",), models=("fake:*",))
    who = principal(hanbit)
    with usage_rules(rule), with_tenant(hanbit), use_clock(FixedClock(NOON)):
        service.record(who, call_type="chat", provider="fake", model="a")  # call_type 이 안 맞다
        service.record(who, call_type="ai.summary", provider="other", model="a")  # 모델이 안 맞다
        assert _used() == {}
        service.record(who, call_type="ai.summary", provider="fake", model="a")
        assert _used() == {("ai.tenant.day", "-"): 1}


def test_call_type_scope_without_call_types_counts_every_call_type(hanbit: Tenant) -> None:
    rule = Rule("every.call_type.day", limit=2, scope="call_type", entry="call")
    who = principal(hanbit)
    with usage_rules(rule), with_tenant(hanbit), use_clock(FixedClock(NOON)):
        for call_type in ("a", "b", "c", "a"):
            service.record(who, call_type=call_type, provider="fake", model="m")
        assert _used() == {
            ("every.call_type.day", "a"): 2,
            ("every.call_type.day", "b"): 1,
            ("every.call_type.day", "c"): 1,
        }


# --- 창 ---------------------------------------------------------------------------------


def test_minute_window_blocks_until_the_next_minute(hanbit: Tenant) -> None:
    rule = Rule("chat.tenant.minute", limit=2, window="minute", entry="http")
    with usage_rules(rule), with_tenant(hanbit):
        with use_clock(FixedClock(NOON + timedelta(seconds=10))):
            counters.consume(ENTRY_HTTP, "chat")
            counters.consume(ENTRY_HTTP, "chat")
            with pytest.raises(UsageLimitExceeded) as raised:
                counters.consume(ENTRY_HTTP, "chat")
        assert raised.value.headers() == {"Retry-After": "50"}
        assert raised.value.extra == {"rule": "chat.tenant.minute", "window": "minute"}
        with use_clock(FixedClock(NOON + timedelta(seconds=60))):
            counters.consume(ENTRY_HTTP, "chat")  # 다음 분 — 새 카운터
        assert sorted(c.window_key for c in UsageCounter.objects.all()) == [
            f"m{int(NOON.timestamp()) // 60}",
            f"m{int(NOON.timestamp()) // 60 + 1}",
        ]


def test_month_window_is_a_kst_calendar_month(hanbit: Tenant) -> None:
    rule = Rule("chat.tenant.month", limit=1, window="month", entry="http")
    last_second = datetime(2026, 2, 28, 14, 59, 59, tzinfo=UTC)  # 서울 2/28 23:59:59
    first_second = datetime(2026, 2, 28, 15, 0, 0, tzinfo=UTC)  # 서울 3/1 00:00:00
    with usage_rules(rule), with_tenant(hanbit):
        with use_clock(FixedClock(last_second)):
            counters.consume(ENTRY_HTTP, "chat")
            with pytest.raises(UsageLimitExceeded) as raised:
                counters.consume(ENTRY_HTTP, "chat")
        assert raised.value.headers() == {"Retry-After": "1"}
        with use_clock(FixedClock(first_second)):
            counters.consume(ENTRY_HTTP, "chat")  # 달이 바뀌었다
        assert sorted(c.window_key for c in UsageCounter.objects.all()) == ["2026-02", "2026-03"]


def test_total_window_never_resets_and_has_no_retry_after(hanbit: Tenant) -> None:
    rule = Rule("trial.tenant.total", limit=1, window="total", entry="http")
    with usage_rules(rule), with_tenant(hanbit):
        with use_clock(FixedClock(NOON)):
            counters.consume(ENTRY_HTTP, "chat")
        with (
            use_clock(FixedClock(NOON + timedelta(days=400))),
            pytest.raises(UsageLimitExceeded) as raised,
        ):
            counters.consume(ENTRY_HTTP, "chat")
        assert raised.value.headers() == {}  # 끝이 없어 Retry-After 가 없다
        counter = UsageCounter.objects.get()
        assert (counter.window_key, counter.window_end) == ("-", None)


# --- soft(DB 길) ------------------------------------------------------------------------


def test_soft_rule_never_blocks_on_the_http_entry_and_keeps_counting(hanbit: Tenant) -> None:
    rule = Rule("chat.tenant.day", limit=1, entry="http", mode="soft")
    with usage_rules(rule), with_tenant(hanbit), use_clock(FixedClock(NOON)):
        for _ in range(4):
            counters.consume(ENTRY_HTTP, "chat")
        assert _used() == {("chat.tenant.day", "-"): 4}


def test_soft_rule_never_blocks_check_and_record(hanbit: Tenant) -> None:
    rule = Rule("llm.tenant.day", limit=0, entry=ENTRY_CALL, mode="soft")
    who = principal(hanbit)
    with usage_rules(rule), with_tenant(hanbit), use_clock(FixedClock(NOON)):
        service.check(who, call_type="chat")
        service.record(who, call_type="chat", provider="fake", model="a")
        service.check(who, call_type="chat")


def test_hard_rule_blocks_while_a_soft_rule_in_the_same_call_only_counts(hanbit: Tenant) -> None:
    hard = Rule("a.tenant.day", limit=1, entry="http")
    soft = Rule("b.tenant.day", limit=1, entry="http", mode="soft")
    with usage_rules(hard, soft), with_tenant(hanbit), use_clock(FixedClock(NOON)):
        counters.consume(ENTRY_HTTP, "chat")
        with pytest.raises(UsageLimitExceeded) as raised:
            counters.consume(ENTRY_HTTP, "chat")
        assert raised.value.extra["rule"] == "a.tenant.day"
        # 거절된 시도는 모두 롤백 — soft 카운터도 1 에 머문다
        assert _used() == {("a.tenant.day", "-"): 1, ("b.tenant.day", "-"): 1}
