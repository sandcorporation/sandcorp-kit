"""공개 진입점 — `record`·`check`(spec/modules/usage.md 「기록 `record`」).

함수 첫 인자는 `Principal` 이다. 한도는 호출자 권한이 아니라 규칙이 정하므로 어떤 주체
(`user`·`client`·`ai`·`system`·`job`)로도 부를 수 있다. 시각은 코어 `Clock` 만 쓴다.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from django.db import transaction

from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import current_tenant
from sandcorp_kit.core.errors import InvalidArgs, NotPermitted
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.usage import counters
from sandcorp_kit.usage.add import add, lock_to_transient
from sandcorp_kit.usage.models import CALL_TYPE_MAX, MODEL_MAX, SUBJECT_MAX, UsageBucket
from sandcorp_kit.usage.pricing import cost, price
from sandcorp_kit.usage.values import Recorded, Usage
from sandcorp_kit.usage.windows import local_date

__all__ = ["Recorded", "Usage", "check", "record"]


def _guard(principal: Principal) -> None:
    if principal.tenant_id is not None and principal.tenant_id != current_tenant().pk:
        raise NotPermitted("다른 테넌트의 주체로는 쓸 수 없다")


def _invalid(field: str, code: str, message: str) -> InvalidArgs:
    return InvalidArgs(message, fields={field: [code]})


def _validate(
    call_type: str, model: str, name: str, subject: str, usage: Usage, at: datetime
) -> None:
    if not call_type or len(call_type) > CALL_TYPE_MAX:
        raise _invalid("call_type", "invalid", f"call_type 은 1–{CALL_TYPE_MAX}자")
    if not model or len(name) > MODEL_MAX:
        raise _invalid("model", "invalid", f"model 은 1–{MODEL_MAX}자")
    if len(subject) > SUBJECT_MAX:
        raise _invalid("subject", "invalid", f"subject 는 {SUBJECT_MAX}자까지")
    if min(usage.input, usage.output, usage.cached) < 0:
        raise _invalid("usage", "invalid", "토큰은 0 이상")
    if at.tzinfo is None:
        raise _invalid("at", "invalid", "at 은 시간대가 있는 시각")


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
    _guard(principal)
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
    key = {"date": local_date(moment), "subject": who, "call_type": call_type, "model": name}
    with lock_to_transient(), transaction.atomic():
        add(UsageBucket, key, deltas)
        counters.observe(call_type, name, at=moment, subject=who)
    return Recorded(cost_usd=spent, unpriced=spent is None)


def check(
    principal: Principal,
    *,
    call_type: str,
    model: str = "",
    subject: str | None = None,
    at: datetime | None = None,
) -> None:
    """읽기만 한다(소비 없음) — `entry=call` 요청 수 규칙을 다음 한 건이 넘으면
    `UsageLimitExceeded`(soft 는 막지 않는다). 확정은 뒤의 `record` 의 몫이다. `subject` 는
    `scope=subject` 규칙이 읽는다."""
    _guard(principal)
    counters.check(call_type, model, at=at, subject=subject or "")
