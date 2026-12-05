"""입구 표(spec/modules/usage.md 「입구」) — 입구마다 성공·거부 시험.

이 판(U01)에 있는 입구: 뷰 데코레이터 `@usage_limited`, `usage.check`, `usage.record`.
나머지 입구는 아래 `LATER` 가 어느 티켓에서 생기는지 적는다 — 그 티켓이 시험을 더하며 표에서 뺀다.
새 입구를 더하려면 표(`spec/modules/usage.md`)와 이 파일에 먼저 더한다.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.usage import service
from sandcorp_kit.usage.errors import UsageLimitExceeded
from sandcorp_kit.usage.guard import usage_limited
from sandcorp_kit.usage.models import UsageBucket, UsageCounter
from sandcorp_kit.usage.rules import Rule
from tests.usage_helpers import NOON, principal, usage_rules

pytestmark = pytest.mark.django_db

SPEC = Path(__file__).resolve().parents[3] / "spec" / "modules" / "usage.md"

# 입구 → 해당 없음인 이유(이 티켓에는 없는 입구)
LATER = {
    "HTTP 미들웨어 `UsageGuardMiddleware`": "해당 없음 — U02",
    "뷰 데코레이터의 `subject=`·`keys=`·MCP 도구": "해당 없음 — U02",
    "ai 호출 `ai.service.run`": "해당 없음 — U05",
    "`usage.reserve` 직접": "해당 없음 — U04",
    "관리 명령·주기 작업": "해당 없음 — U04·U07",
    "값 쓰기 `set_limit`": "해당 없음 — U03",
}

HTTP = Rule("chat.tenant.day", limit=2, entry="http", call_types=("chat",))
CALL = Rule("llm.tenant.day", limit=2, entry="call", call_types=("chat",))


@pytest.fixture
def hanbit() -> Tenant:
    return Tenant.objects.create(slug="hanbit", name="한빛")


def _record(tenant: Tenant) -> None:
    service.record(principal(tenant), call_type="chat", provider="fake", model="demo-small")


def _view() -> Callable[[], str]:
    @usage_limited("chat")
    def view() -> str:
        return "ok"

    return view


def test_decorator_passes_until_the_limit_then_429(hanbit: Tenant) -> None:
    view = _view()
    with usage_rules(HTTP), with_tenant(hanbit), use_clock(FixedClock(NOON)):
        assert [view(), view()] == ["ok", "ok"]
        with pytest.raises(UsageLimitExceeded) as raised:
            view()
        counter = UsageCounter.objects.get()
    assert raised.value.status == 429
    assert raised.value.headers() == {"Retry-After": "43200"}
    assert raised.value.extra == {"rule": "chat.tenant.day", "window": "day"}
    assert counter.used == 2  # 거절된 시도는 한도를 쓰지 않는다


def test_decorator_does_not_call_the_view_when_over(hanbit: Tenant) -> None:
    calls: list[int] = []

    @usage_limited("chat")
    def view() -> None:
        calls.append(1)

    zero = Rule("chat.tenant.day", limit=0, entry="http")
    with usage_rules(zero), with_tenant(hanbit), pytest.raises(UsageLimitExceeded):
        view()
    assert calls == []


def test_decorator_rejects_async_functions() -> None:
    async def view() -> None: ...

    with pytest.raises(TypeError):
        usage_limited("chat")(view)


def test_decorator_ignores_other_call_types_and_call_entry_rules(hanbit: Tenant) -> None:
    other = usage_limited("other")(lambda: "ok")
    with usage_rules(HTTP, CALL), with_tenant(hanbit), use_clock(FixedClock(NOON)):
        for _ in range(5):
            assert other() == "ok"
        assert UsageCounter.objects.count() == 0


def test_check_passes_below_and_rejects_at_the_limit(hanbit: Tenant) -> None:
    with usage_rules(CALL), with_tenant(hanbit), use_clock(FixedClock(NOON)):
        service.check(principal(hanbit), call_type="chat")
        _record(hanbit)
        _record(hanbit)
        with pytest.raises(UsageLimitExceeded) as raised:
            service.check(principal(hanbit), call_type="chat")
    assert raised.value.extra == {"rule": "llm.tenant.day", "window": "day"}


def test_record_succeeds_and_is_never_rejected(hanbit: Tenant) -> None:
    with usage_rules(CALL), with_tenant(hanbit), use_clock(FixedClock(NOON)):
        for _ in range(4):
            _record(hanbit)  # 한도 2 를 넘어도 던지지 않는다
        assert (UsageBucket.objects.get().requests, UsageCounter.objects.get().used) == (4, 4)


def test_entry_separation_http_rules_ignore_record_and_call_rules_ignore_decorator(
    hanbit: Tenant,
) -> None:
    """한 규칙은 한 입구에서만 센다 — 같은 `call_type` 이라도 입구가 다르면 서로 모른다."""
    view = _view()
    with usage_rules(HTTP, CALL), with_tenant(hanbit), use_clock(FixedClock(NOON)):
        view()
        _record(hanbit)
        _record(hanbit)
        used = {c.rule_key: c.used for c in UsageCounter.objects.all()}
    assert used == {"chat.tenant.day": 1, "llm.tenant.day": 2}


def test_not_applicable_entrances_are_named_in_the_spec() -> None:
    text = SPEC.read_text(encoding="utf-8")
    for entrance, reason in LATER.items():
        assert entrance in text, entrance
        assert reason in text, reason
