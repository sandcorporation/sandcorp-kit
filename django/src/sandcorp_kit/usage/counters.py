"""카운터 — 한도를 읽는 쪽(spec/modules/usage.md 「카운터와 넘침 없음」).

`UsageCounter(tenant, rule_key, scope_key, window_key)` 한 행이 규칙 하나의 창 하나다.
**한도의 정본은 카운터이고 일 버킷은 보고용이다** — 한도 판정은 카운터만 보고 버킷에서
카운터를 다시 만들지 않는다.

- `consume` — 막는 입구(HTTP 미들웨어·`@usage_limited`)가 올린다. 조건부 UPDATE 한 문장
  (`WHERE used + 1 <= :limit`)이라 동시 호출이 한도를 넘길 수 없다. 영향 0행 = 한도 초과.
  한 호출에 맞는 카운터가 여럿이면 한 `atomic` 안에서 규칙 키 순서로 올리고 하나라도 막히면
  통째로 롤백한다(거절된 시도는 한도를 쓰지 않는다 — 교착도 순서로 줄인다).
- `observe` — `record` 가 올린다. 조건 없이 더한다(이미 일어난 호출 — 못 막는다).
- `check` — 읽기만(소비 없음). 넘으면 같은 오류를 낸다.
"""

from __future__ import annotations

from datetime import datetime

from django.db import transaction
from django.db.models import F

from sandcorp_kit.core.clock import now
from sandcorp_kit.core.scoped import scoped_update
from sandcorp_kit.usage.add import add, lock_to_transient
from sandcorp_kit.usage.errors import UsageLimitExceeded
from sandcorp_kit.usage.models import UsageCounter
from sandcorp_kit.usage.rules import ENTRY_CALL, REQUESTS, Rule, limit_of, rules
from sandcorp_kit.usage.windows import Window, retry_after, window_of

TENANT_SCOPE_KEY = "-"


def _applicable(entry: str, call_type: str, model: str) -> list[Rule]:
    """이 입구가 세는 요청 수 규칙 중 이 호출에 맞는 것 — 규칙 키 순서."""
    return [
        rule
        for rule in rules()
        if rule.measure == REQUESTS and rule.entry == entry and rule.counts(call_type, model)
    ]


def _key(rule: Rule, window: Window) -> dict[str, object]:
    return {"rule_key": rule.key, "scope_key": TENANT_SCOPE_KEY, "window_key": window.key}


def _exceeded(rule: Rule, window: Window, at: datetime) -> UsageLimitExceeded:
    return UsageLimitExceeded(
        "사용 한도를 넘었다",
        rule=rule.key,
        window=window.name,
        retry_after=retry_after(window, at),
    )


def consume(entry: str, call_type: str, model: str = "", *, at: datetime | None = None) -> None:
    """`entry` 입구가 세는 요청 수 규칙 모두에 1 을 올린다. 하나라도 넘으면 `UsageLimitExceeded`
    (올린 것은 모두 롤백)."""
    moment = at or now()
    chosen = _applicable(entry, call_type, model)
    if not chosen:
        return
    with lock_to_transient(), transaction.atomic():
        for rule in chosen:
            window = window_of(rule.window, moment)
            if not _consume_one(rule, window):
                raise _exceeded(rule, window, moment)


def _consume_one(rule: Rule, window: Window) -> bool:
    key = _key(rule, window)
    limit = limit_of(rule)
    rows = UsageCounter.objects.filter(**key, used__lt=limit)  # used + 1 <= limit
    if scoped_update(rows, used=F("used") + 1):
        return True
    if UsageCounter.objects.filter(**key).exists():
        return False  # 행은 있는데 조건이 안 맞았다 — 한도 초과
    add(UsageCounter, key, {"used": 0}, defaults={"window_end": window.end})  # 행만 보장한다
    return bool(scoped_update(rows, used=F("used") + 1))


def observe(call_type: str, model: str, *, at: datetime) -> None:
    """`record` 쪽 — `entry=call` 요청 수 규칙의 카운터에 조건 없이 1 을 더한다."""
    for rule in _applicable(ENTRY_CALL, call_type, model):
        window = window_of(rule.window, at)
        add(UsageCounter, _key(rule, window), {"used": 1}, defaults={"window_end": window.end})


def check(call_type: str, model: str = "", *, at: datetime | None = None) -> None:
    """`entry=call` 요청 수 규칙을 읽기만 한다 — 다음 한 건이 한도를 넘으면 `UsageLimitExceeded`."""
    moment = at or now()
    for rule in _applicable(ENTRY_CALL, call_type, model):
        window = window_of(rule.window, moment)
        used = UsageCounter.objects.filter(**_key(rule, window)).values_list("used", flat=True)
        if (used.first() or 0) + 1 > limit_of(rule):
            raise _exceeded(rule, window, moment)
