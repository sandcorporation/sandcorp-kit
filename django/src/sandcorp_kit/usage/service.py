"""공개 진입점 — `record`·`check`(spec/modules/usage.md 「기록 `record`」).

함수 첫 인자는 `Principal` 이다. 한도는 호출자 권한이 아니라 규칙이 정하므로 어떤 주체
(`user`·`client`·`ai`·`system`·`job`)로도 부를 수 있다. 시각은 코어 `Clock` 만 쓴다.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from django.db import transaction

from sandcorp_kit.core.clock import now
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.usage import counters, exporting, validation
from sandcorp_kit.usage.add import add, lock_to_transient
from sandcorp_kit.usage.bucket_import import BucketRow, import_buckets
from sandcorp_kit.usage.models import UsageBucket
from sandcorp_kit.usage.pricing import cost, price
from sandcorp_kit.usage.reservation import expire, prune, release, reserve, settle
from sandcorp_kit.usage.values import Amounts, Recorded, Reservation, Usage
from sandcorp_kit.usage.windows import local_date

__all__ = [
    "Amounts",
    "BucketRow",
    "Recorded",
    "Reservation",
    "Usage",
    "check",
    "expire",
    "import_buckets",
    "prune",
    "record",
    "release",
    "reserve",
    "settle",
]


def _validate(
    call_type: str, model: str, name: str, subject: str, usage: Usage, at: datetime
) -> None:
    validation.check_names(call_type, model, name, subject)
    if min(usage.input, usage.output, usage.cached) < 0:
        raise validation.invalid("usage", "invalid", "토큰은 0 이상")
    validation.check_moment(at)


def record(
    principal: Principal,
    *,
    call_type: str,
    model: str,
    provider: str | None = None,
    usage: Usage = Usage(),  # noqa: B008 — 불변 값
    subject: str | None = None,
    at: datetime | None = None,
) -> Recorded:
    """이미 일어난 호출을 센다 — 일 버킷에 더하고 `entry=call` 규칙의 카운터를 **조건 없이** 올린다.

    **관측 전용이다**: 한도를 못 막는다(막는 것은 호출 앞 `check`·데코레이터). 모르는 모델은
    비용 0 이 아니라 `unpriced_requests` 를 올린다. 같은 호출을 두 번 `record` 하면 두 번
    더해진다(중복 제거 키는 두지 않는다). 바깥 `atomic` 안이면 그것이 롤백될 때 함께 롤백된다.
    """
    validation.guard(principal)
    moment = at or now()
    name = f"{provider}:{model}" if provider else model
    who = subject or ""
    _validate(call_type, model, name, who, usage, moment)
    unit = price(model, provider)
    spent: Decimal | None = None if unit is None else cost(unit, usage)
    deltas: dict[str, int | Decimal] = {
        "requests": 1,
        "input_tokens": usage.input,
        "output_tokens": usage.output,
        "cached_tokens": usage.cached,
    }
    if spent is None:
        deltas["unpriced_requests"] = 1
    else:
        deltas["cost_usd"] = spent
    day = local_date(moment)
    key = {"date": day, "subject": who, "call_type": call_type, "model": name}
    with lock_to_transient(), transaction.atomic():
        # 잠금 순서는 `settle`·`expire` 와 같다 — 카운터 먼저, 버킷은 그 뒤
        fast = counters.observe(
            call_type,
            name,
            at=moment,
            subject=who,
            amounts=Amounts(
                requests=1, tokens=usage.tokens, cost_usd=Decimal(0) if spent is None else spent
            ),
        )
        add(UsageBucket, key, deltas)
        exporting.emit(
            kind="record",
            day=day,
            call_type=call_type,
            model=name,
            subject=who,
            requests=1,
            usage=usage,
            cost_usd=spent,
        )
        counters.observe_cached(fast)  # 캐시는 모든 DB 쓰기 뒤
    return Recorded(cost_usd=spent, unpriced=spent is None)


def check(
    principal: Principal,
    *,
    call_type: str,
    model: str = "",
    subject: str | None = None,
    amounts: Amounts = Amounts(),  # noqa: B008 — 불변 값
    at: datetime | None = None,
) -> None:
    """읽기만 한다(소비 없음) — `entry=call` 요청 수 규칙과, `amounts` 를 주면 토큰·비용 규칙을 다음
    한 건(`used + reserved + amounts`)이 넘으면 `UsageLimitExceeded`(soft 는 막지 않는다). 확정은
    뒤의 `reserve`·`record` 의 몫이다. `subject` 는 `scope=subject` 규칙이 읽는다."""
    validation.guard(principal)
    counters.check(call_type, model, at=at, subject=subject or "", amounts=amounts)
