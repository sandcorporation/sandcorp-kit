"""카운터 — 한도를 읽는 쪽(spec/modules/usage.md 「카운터와 넘침 없음」).

`UsageCounter(tenant, rule_key, scope_key, window_key)` 한 행이 규칙 하나의 범위 하나·창 하나다.
**한도의 정본은 카운터이고 일 버킷은 보고용이다** — 한도 판정은 카운터만 보고 버킷에서
카운터를 다시 만들지 않는다.

- `consume` — 막는 입구(HTTP 미들웨어·`@usage_limited`)가 올린다. hard 규칙은 조건부 UPDATE 한
  문장(`WHERE used + 1 <= :limit`)이라 동시 호출이 한도를 넘길 수 없다. 영향 0행 = 한도 초과.
  한 호출에 맞는 카운터가 여럿이면 한 `atomic` 안에서 `(규칙 key, scope_key)` 순서로 올리고
  하나라도 막히면 통째로 롤백한다(거절된 시도는 한도를 쓰지 않는다 — 교착도 순서로 줄인다).
  soft 규칙은 막지 않고 센다.
- `observe` — `record` 가 올린다. 조건 없이 더한다(이미 일어난 호출 — 못 막는다).
- `check` — 읽기만(소비 없음). 넘으면 같은 오류를 낸다.

`USAGE["REQUESTS_BACKEND"] = "cache"` 면 분 창 요청 수 규칙은 DB 가 아니라 `KitCache` 로 센다
(`cachepath` — 캐시 오류에도 DB 로 대신 세지 않는다). 한 호출에 둘이 섞이면 DB 쪽을 먼저 올리고
캐시를 같은 `atomic` 의 마지막에 올린다.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass
from datetime import datetime

from django.db import transaction
from django.db.models import F

from sandcorp_kit.core.clock import now
from sandcorp_kit.core.scoped import scoped_update
from sandcorp_kit.usage import cachepath
from sandcorp_kit.usage.add import add, lock_to_transient
from sandcorp_kit.usage.cachepath import Hit, ops_log
from sandcorp_kit.usage.conf import BACKEND_CACHE, requests_backend
from sandcorp_kit.usage.context import NONE_KEY, Call, scope_key
from sandcorp_kit.usage.errors import LimitKeyMissing, UsageLimitExceeded
from sandcorp_kit.usage.models import UsageCounter
from sandcorp_kit.usage.rules import (
    ENTRY_CALL,
    REQUESTS,
    SOFT,
    TOKENS,
    Rule,
    active_rules,
)
from sandcorp_kit.usage.values import Amounts
from sandcorp_kit.usage.windows import MINUTE, Window, retry_after, window_of

TENANT_SCOPE_KEY = NONE_KEY


def _applicable(entry: str, call_type: str, model: str) -> list[Rule]:
    """이 입구가 세는 요청 수 규칙 중 이 호출에 맞는 것 — 규칙 키 순서."""
    return [
        rule
        for rule in active_rules()
        if rule.measure == REQUESTS and rule.entry == entry and rule.counts(call_type, model)
    ]


def _hits(entry: str, call: Call, moment: datetime) -> list[Hit]:
    """이 호출이 닿는 카운터들 — `(규칙 key, scope_key)` 순서(잠금 순서).

    맞는 `key:` 범위의 키 값이 빠졌으면 hard 규칙은 `LimitKeyMissing`(닫힘 — 아무것도 올리기 전에),
    soft 규칙은 건너뛰고 운영 로그."""
    cached = requests_backend() == BACKEND_CACHE
    found: list[Hit] = []
    for rule in _applicable(entry, call.call_type, call.model):
        key = scope_key(rule, call)
        if key is None:
            if rule.mode == SOFT:
                ops_log.warning("사용량 한도 키가 없어 건너뛴다 rule=%s", rule.key)
                continue
            raise LimitKeyMissing("한도 키가 없다", rule=rule.key)
        window = window_of(rule.window, moment)
        found.append(Hit(rule, key, window, rule.limit, cached and rule.window == MINUTE))
    return sorted(found, key=lambda hit: (hit.rule.key, hit.scope_key))


def _key(hit: Hit) -> dict[str, object]:
    return {"rule_key": hit.rule.key, "scope_key": hit.scope_key, "window_key": hit.window.key}


def _exceeded(hit: Hit, at: datetime) -> UsageLimitExceeded:
    return UsageLimitExceeded(
        "사용 한도를 넘었다",
        rule=hit.rule.key,
        window=hit.window.name,
        retry_after=retry_after(hit.window, at),
    )


def consume(
    entry: str,
    call_type: str,
    model: str = "",
    *,
    at: datetime | None = None,
    subject: str = "",
    keys: Mapping[str, str] | None = None,
) -> None:
    """`entry` 입구가 세는 요청 수 규칙 모두에 1 을 올린다. hard 규칙 하나라도 넘으면
    `UsageLimitExceeded`(DB 쪽에서 올린 것은 모두 롤백). 캐시 길 hard 규칙의 캐시 오류는
    `UsageUnavailable`(DB 대체 없음)."""
    moment = at or now()
    hits = _hits(entry, Call(call_type, model, subject, keys or {}), moment)
    if not hits:
        return
    stored = [hit for hit in hits if not hit.cached]
    fast = [hit for hit in hits if hit.cached]
    scope: AbstractContextManager[object] = transaction.atomic() if stored else nullcontext()
    with lock_to_transient(), scope:
        for hit in stored:
            if not _consume_one(hit):
                raise _exceeded(hit, moment)
        for hit in fast:  # 캐시는 마지막 — 실패하면 위의 DB 쪽이 롤백된다
            if not cachepath.count(hit):
                raise _exceeded(hit, moment)
        for hit in stored:  # 경보는 마지막 — 롤백될 호출은 경보도 내지 않는다
            if hit.soft:
                _warn_once(hit)


def _consume_one(hit: Hit) -> bool:
    key = _key(hit)
    defaults = {"window_end": hit.window.end}
    if hit.rule.mode == SOFT:  # 막지 않고 센다
        add(UsageCounter, key, {"used": 1}, defaults=defaults)
        return True
    rows = UsageCounter.objects.filter(**key, used__lt=hit.limit)  # used + 1 <= limit
    if scoped_update(rows, used=F("used") + 1):
        return True
    if UsageCounter.objects.filter(**key).exists():
        return False  # 행은 있는데 조건이 안 맞았다 — 한도 초과
    add(UsageCounter, key, {"used": 0}, defaults=defaults)  # 행만 보장한다
    return bool(scoped_update(rows, used=F("used") + 1))


def _warn_once(hit: Hit) -> None:
    """soft 규칙이 이 창에서 한도를 처음 넘었으면 `warned_at` 을 표시하고 경보 한 번. 표시는 조건부
    UPDATE 한 문장이라(`warned_at IS NULL AND used + reserved > limit`) 동시 호출 중 하나만 1행을
    얻는다."""
    rows = UsageCounter.objects.filter(
        **_key(hit), warned_at__isnull=True, used__gt=hit.limit - F("reserved")
    )
    if scoped_update(rows, warned_at=now()):
        cachepath.warn(hit)


@dataclass(frozen=True, slots=True)
class Held:
    """한 호출이 닿는 카운터 하나와 올릴 양(`measure` 의 단위 — 요청 수·토큰·마이크로달러)."""

    hit: Hit
    measure: str
    amount: int

    @property
    def stored(self) -> bool:
        """DB 카운터 쪽인가(분 창 요청 수의 캐시 길이 아니면)."""
        return not self.hit.cached


def _amount(rule: Rule, amounts: Amounts) -> int:
    if rule.measure == REQUESTS:
        return amounts.requests
    if rule.measure == TOKENS:
        return amounts.tokens
    return amounts.cost_micro  # COST_USD


def call_hits(
    call_type: str,
    model: str,
    moment: datetime,
    amounts: Amounts,
    *,
    subject: str = "",
    keep_zero: bool = False,
) -> list[Held]:
    """`reserve`·`record`·`check` 가 닿는 카운터 — `entry=call` 요청 수 규칙과 토큰·비용 규칙 중 이
    호출에 맞고 올릴 양이 0 이 아닌 것. `(규칙 key, scope_key)` 순서(잠금 순서).

    `keep_zero`(`reserve`)는 양이 0 인 맞는 규칙도 남긴다 — 상한을 몰라 0 으로 잡아도 규칙·창
    귀속이 `holds` 에 있어야 정산의 실제 값이 그 카운터 `used` 에 든다."""
    cached = requests_backend() == BACKEND_CACHE
    call = Call(call_type, model, subject)
    found: list[Held] = []
    for rule in active_rules():
        if not rule.counts(call_type, model):
            continue
        if rule.measure == REQUESTS and rule.entry != ENTRY_CALL:
            continue
        amount = _amount(rule, amounts)
        key = scope_key(rule, call)
        if key is None or amount < 0 or (amount == 0 and not keep_zero):
            continue
        window = window_of(rule.window, moment)
        fast = cached and rule.window == MINUTE and rule.measure == REQUESTS
        found.append(Held(Hit(rule, key, window, rule.limit, fast), rule.measure, amount))
    return sorted(found, key=lambda held: (held.hit.rule.key, held.hit.scope_key))


def hold(helds: Sequence[Held], moment: datetime) -> None:
    """DB 카운터마다 예약량을 `reserved` 에 올린다 — hard 는 조건부 UPDATE 한 문장
    (`used + reserved + :a <= :limit`)이고 0행이면 `UsageLimitExceeded`. 부르는 쪽이 한 `atomic` 을
    쥔다(하나라도 막히면 앞서 올린 것이 통째로 롤백된다). soft 는 막지 않고 올린다."""
    for held in helds:
        if held.stored and not _hold_one(held):
            raise _exceeded(held.hit, moment)


def _hold_one(held: Held) -> bool:
    hit, amount = held.hit, held.amount
    key = _key(hit)
    defaults = {"window_end": hit.window.end}
    if amount == 0:  # 더하는 것이 없다 — 넘침이 아니다. 정산이 쓸 행만 보장한다
        add(UsageCounter, key, {"reserved": 0}, defaults=defaults)
        return True
    if hit.rule.mode == SOFT:  # 막지 않고 센다
        add(UsageCounter, key, {"reserved": amount}, defaults=defaults)
        return True
    # used + reserved + amount <= limit  ⟺  used <= limit - amount - reserved
    rows = UsageCounter.objects.filter(**key, used__lte=hit.limit - amount - F("reserved"))
    if scoped_update(rows, reserved=F("reserved") + amount):
        return True
    if UsageCounter.objects.filter(**key).exists():
        return False  # 행은 있는데 조건이 안 맞았다 — 한도 초과
    add(UsageCounter, key, {"reserved": 0}, defaults=defaults)  # 행만 보장한다
    return bool(scoped_update(rows, reserved=F("reserved") + amount))


def hold_cached(helds: Sequence[Held], moment: datetime) -> None:
    """캐시 길 카운터(분 창 요청 수) — DB 쪽을 다 올린 **뒤** 같은 `atomic` 의 끝에서 센다."""
    for held in helds:
        if (
            not held.stored
            and held.amount > 0
            and not cachepath.count(held.hit, held.amount, undo=True)
        ):
            raise _exceeded(held.hit, moment)


def warn_held(helds: Sequence[Held]) -> None:
    """경보는 마지막 — 롤백될 호출은 경보도 내지 않는다."""
    for held in helds:
        if held.stored and held.hit.soft:
            _warn_once(held.hit)


def warn_settled(holds: Sequence[Mapping[str, object]]) -> None:
    """정산 뒤 soft 카운터의 경보 — 실제 값이 예약량을 넘어 한도를 넘었을 수 있다."""
    soft = {rule.key: rule for rule in active_rules() if rule.mode == SOFT}
    for entry in holds:
        rule = soft.get(str(entry["rule"]))
        if rule is not None:
            window = Window(rule.window, str(entry["window"]), None)
            _warn_once(Hit(rule, str(entry["scope"]), window, rule.limit, False))


def observe(
    call_type: str,
    model: str,
    *,
    at: datetime,
    subject: str = "",
    amounts: Amounts = Amounts(),  # noqa: B008 — 불변 값
) -> list[Held]:
    """`record` 쪽 — `entry=call` 요청 수·토큰·비용 규칙의 DB 카운터 `used` 에 조건 없이 더한다
    (이미 일어난 호출이라 못 막는다 — 관측 전용). `(규칙 key, scope_key)` 순서라 `settle`·`expire`
    와 같은 카운터 → 버킷 잠금 순서의 앞 절반이다. 캐시 길 카운터는 건드리지 않고 돌려준다 —
    부르는 쪽이 DB 쓰기를 다 마친 뒤 `observe_cached` 로 센다."""
    fast: list[Held] = []
    for held in call_hits(call_type, model, at, amounts, subject=subject):
        if held.hit.cached:
            fast.append(held)
            continue
        add(
            UsageCounter,
            _key(held.hit),
            {"used": held.amount},
            defaults={"window_end": held.hit.window.end},
        )
        if held.hit.soft:
            _warn_once(held.hit)
    return fast


def observe_cached(helds: Sequence[Held]) -> None:
    """캐시 길 관측 — 모든 DB 쓰기 뒤(바깥이 롤백돼도 캐시는 못 되돌리므로 마지막에)."""
    for held in helds:
        cachepath.observed(held.hit, held.amount)


def check(
    call_type: str,
    model: str = "",
    *,
    at: datetime | None = None,
    subject: str = "",
    amounts: Amounts = Amounts(),  # noqa: B008 — 불변 값
) -> None:
    """읽기만 한다 — 다음 한 건(`amounts`)이 `used + reserved` 위에 얹혀 한도를 넘으면
    `UsageLimitExceeded`. soft 규칙은 막지 않는다."""
    moment = at or now()
    for held in call_hits(call_type, model, moment, amounts, subject=subject):
        hit = held.hit
        if hit.soft:
            continue
        if hit.cached:
            used = cachepath.used(hit)
            reserved = 0
        else:
            row = UsageCounter.objects.filter(**_key(hit)).values_list("used", "reserved").first()
            used, reserved = row or (0, 0)
        if used is not None and used + reserved + held.amount > hit.limit:
            raise _exceeded(hit, moment)
