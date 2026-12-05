"""예약·정산·정리 — `reserve`·`settle`·`release`·`expire`·`prune`.

(spec/modules/usage.md 「예약·정산」) 호출 앞에 상한을 잡고(`reserve`), 호출이 끝나면 실제 값으로
확정하거나(`settle`) 아무것도 쓰지 않았으면 전액 돌려준다(`release`). 정산이 안 오면
`expires_at` 이 지난 뒤 `expire` 가 예약액으로 확정한다.

- **넘침 없음** — `reserve` 는 맞는 카운터마다 조건부 UPDATE 한 문장
  (`used + reserved + :a <= :limit`)으로 `reserved` 를 올린다. 행 잠금이 같은 카운터의 동시 예약을
  한 줄로 세워 합이 한도를 넘지 못한다. 카운터가 여럿이면 한 `atomic` 안에서 `(규칙 key, scope_key)`
  순서로 올리고 하나라도 막히면 통째로 롤백한다.
- **예약 행이 먼저** — `settle`·`release`·`expire` 는 한 `atomic` 안에서 예약 행을 조건부로 전이
  (`open → settled·released·expired`)한 **뒤** 카운터·버킷을 쓴다. 같은 예약을 두 번 정산해도 둘째는
  0행·`False` 이고 아무것도 바뀌지 않는다. 만료가 먼저면 늦은 정산은 `False`.
- **재시도 없음** — 교착·잠금 시간 초과는 `Transient` 로 올린다(`lock_to_transient`). 재시작은
  최상위 트랜잭션을 연 쪽의 일이다.
- **바깥 `atomic` 금지는 `reserve` 만** — 호출 앞 예약은 자기 트랜잭션으로 커밋해야 호출이 나간 뒤
  바깥이 롤백돼도 예약이 남는다(`TESTING` 은 제외). `record`·`settle`·`release` 는 바깥 안에서
  부를 수 있다(바깥이 롤백되면 함께 롤백).
"""

from __future__ import annotations

import logging
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Final

from django.db import connection, transaction
from django.db.models import F, Q

from sandcorp_kit.core.clock import now
from sandcorp_kit.core.conf import kit_settings
from sandcorp_kit.core.context import current_tenant
from sandcorp_kit.core.errors import KitConfigError, NotPermitted, Transient
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.core.scoped import scoped_update
from sandcorp_kit.core.transitions import DONE, FAILED, NOW, OPEN, Edge, StateMachine
from sandcorp_kit.usage import counters, exporting, validation
from sandcorp_kit.usage.add import add, lock_to_transient
from sandcorp_kit.usage.counters import Held
from sandcorp_kit.usage.errors import UnpricedModel
from sandcorp_kit.usage.models import UsageBucket, UsageCounter, UsageReservation
from sandcorp_kit.usage.pricing import cost, micro, price_by_name
from sandcorp_kit.usage.rules import COST_USD, HARD, REQUESTS, TOKENS, active_rules
from sandcorp_kit.usage.signals import reservation_expired
from sandcorp_kit.usage.values import Amounts, Reservation, Usage
from sandcorp_kit.usage.windows import local_date

__all__ = ["RESERVATIONS", "ExpireReport", "expire", "prune", "release", "reserve", "settle"]

ops_log = logging.getLogger("sandcorp_kit.ops")

DEFAULT_TTL: Final = timedelta(minutes=15)
# 창이 끝난 뒤 이만큼 지난 카운터를 `prune` 이 지운다.
PRUNE_AFTER: Final = timedelta(days=2)
# `expire` 가 한 번에 확정하는 예약 수 — 더 있으면 다음 회차가 이어 한다.
EXPIRE_BATCH: Final = 500
# 어긋남을 운영 알림으로 낼 때 한 번에 적는 항목 수.
MISMATCH_SHOWN: Final = 20

_S = UsageReservation.Status
# 상태 전이표(M0.2 ②). 만료는 시한이 지난 열린 예약에서만(`expires_at <= 지금`) — 시한 전에는
# 정산·해제만 닫을 수 있다. 정산·해제는 시한 뒤에도 아직 열려 있으면 받는다(응답이 늦게 온 경우).
RESERVATIONS = StateMachine(
    UsageReservation,
    kinds={
        _S.OPEN: OPEN,
        _S.SETTLED: DONE,
        _S.RELEASED: DONE,
        _S.EXPIRED: FAILED,
    },
    initial={_S.OPEN},
    edges={
        "settle": Edge({_S.OPEN}, _S.SETTLED),
        "release": Edge({_S.OPEN}, _S.RELEASED),
        "expire": Edge({_S.OPEN}, _S.EXPIRED, where=Q(expires_at__lte=NOW)),
    },
)


def _testing() -> bool:
    return bool(kit_settings().get("TESTING", False))


def _hold_json(held: Held) -> dict[str, object]:
    return {
        "rule": held.hit.rule.key,
        "scope": held.hit.scope_key,
        "window": held.hit.window.key,
        "measure": held.measure,
        "amount": held.amount,
    }


def _validate_amounts(amounts: Amounts) -> None:
    ints = (amounts.requests, amounts.tokens)
    if any(isinstance(n, bool) or not isinstance(n, int) or n < 0 for n in ints):
        raise validation.invalid("amounts", "invalid", "요청 수·토큰은 0 이상의 정수")
    if not amounts.cost_usd.is_finite() or amounts.cost_usd < 0:
        raise validation.invalid("amounts", "invalid", "비용은 0 이상의 유한한 수")


def _require_priced(call_type: str, model: str) -> None:
    """비용 hard 규칙이 걸리는 호출은 단가가 있어야 상한을 안다 — 없으면 설정 오류로 거절한다
    (한도 없이 통과시키지 않는다)."""
    if price_by_name(model) is not None:
        return
    for rule in active_rules():
        if rule.measure == COST_USD and rule.mode == HARD and rule.counts(call_type, model):
            raise UnpricedModel(
                f"비용 hard 규칙 {rule.key} 이 걸린 호출의 모델 {model!r} 에 단가가 없다 — "
                "USAGE['PRICES'] 에 넣는다"
            )


def reserve(
    principal: Principal,
    *,
    call_type: str,
    model: str,
    amounts: Amounts = Amounts(),  # noqa: B008 — 불변 값
    subject: str | None = None,
    ttl: timedelta = DEFAULT_TTL,
    at: datetime | None = None,
) -> Reservation:
    """호출 앞에 `amounts`(상한)를 잡는다 — 맞는 카운터마다 조건부 UPDATE 로 `reserved` 를 올리고,
    넘으면 `UsageLimitExceeded`(앞서 올린 것은 모두 롤백 — 거절된 시도는 한도를 쓰지 않는다).

    예약 행(`UsageReservation`)은 요청받은 원래 상한과 버킷 귀속을 `holds` 와 따로 같은 트랜잭션에
    남긴다 — 맞는 규칙이 하나도 없어 `holds` 가 비어도 행은 만든다. 비용 hard 규칙이 걸리는데 모델에
    단가가 없으면 `UnpricedModel`(설정 오류, 카운터 불변). 바깥 `atomic` 안에서 부르면
    `KitConfigError`(`TESTING` 제외). 교착·잠금 시간 초과는 `Transient` — 다시 하는 것은 부른 쪽의
    일이다. `ttl` 이 지나도 정산이 없으면 `expire` 가 예약액으로 확정한다.
    """
    validation.guard(principal)
    if connection.in_atomic_block and not _testing():
        raise KitConfigError(
            "usage.reserve 는 바깥 transaction.atomic 안에서 부를 수 없다 — 호출이 나간 뒤 바깥이 "
            "롤백되면 예약이 사라진다(호출 앞 예약은 자기 트랜잭션으로 커밋한다)"
        )
    moment = at or now()
    who = subject or ""
    validation.check_names(call_type, model, model, who)
    validation.check_moment(moment)
    _validate_amounts(amounts)
    if ttl <= timedelta(0):
        raise validation.invalid("ttl", "invalid", "ttl 은 0 보다 길어야 한다")
    _require_priced(call_type, model)
    helds = counters.call_hits(call_type, model, moment, amounts, subject=who, keep_zero=True)
    stored = [held for held in helds if held.stored]
    row = UsageReservation(
        call_type=call_type,
        model=model,
        subject=who,
        amounts=amounts.as_json(),
        bucket_date=local_date(moment),
        holds=[_hold_json(held) for held in stored],
        created_at=moment,
        expires_at=moment + ttl,
    )
    RESERVATIONS.check_initial(_S.OPEN, row)
    with lock_to_transient(), transaction.atomic():
        counters.hold(stored, moment)
        row.save(force_insert=True)
        counters.hold_cached(helds, moment)  # 캐시는 마지막 — 실패하면 위의 DB 쪽이 롤백된다
        counters.warn_held(stored)
    return Reservation(
        id=row.pk, tenant_id=str(row.tenant_id), amounts=amounts, expires_at=row.expires_at
    )


def _own(reservation: Reservation) -> None:
    if reservation.tenant_id != str(current_tenant().pk):
        raise NotPermitted("다른 테넌트의 예약이다")


def _locked(reservation_id: int) -> UsageReservation:
    """예약 행을 잠가 읽는다(방금 이 트랜잭션이 전이시킨 행 — 잠금 읽기는 늘 최신을 본다)."""
    return (
        UsageReservation.objects.select_for_update().get(  # check_tenancy: allow — 같은 행 재조회
            pk=reservation_id
        )
    )


def _holds(row: UsageReservation) -> list[Mapping[str, Any]]:
    holds: list[Mapping[str, Any]] = list(row.holds)
    return sorted(holds, key=lambda h: (h["rule"], h["scope"], h["window"]))


def _move(entry: Mapping[str, Any], *, used: int) -> None:
    """카운터 하나에서 `reserved` 를 빼고 `used` 에 더한다(조건 없음 — 이미 쓴 것이다)."""
    amount = int(entry["amount"])
    rows = UsageCounter.objects.filter(
        rule_key=entry["rule"], scope_key=entry["scope"], window_key=entry["window"]
    )
    if not scoped_update(rows, reserved=F("reserved") - amount, used=F("used") + used):
        ops_log.error(
            "사용량 예약의 카운터가 없다 rule=%s scope=%s window=%s",
            entry["rule"],
            entry["scope"],
            entry["window"],
        )


def _actual(entry: Mapping[str, Any], amounts: Amounts, usage: Usage, spent: int | None) -> int:
    """정산이 `used` 에 더할 실제 값 — 측정값마다. 단가를 몰라 비용을 못 센 호출은 잡은 양으로."""
    measure = entry["measure"]
    if measure == REQUESTS:
        return amounts.requests
    if measure == TOKENS:
        return usage.tokens
    return int(entry["amount"]) if spent is None else spent


def settle(reservation: Reservation, usage: Usage, *, charge_reserved: bool = False) -> bool:
    """예약을 실제 `usage` 로 확정한다 — 잡은 만큼 `reserved` 를 빼고 실제 값을 `used`(조건 없음)와
    일 버킷에 더한다. 이미 끝난 예약(두 번째 정산·해제·만료가 먼저)이면 아무것도 안 하고 `False`.

    `charge_reserved=True` 는 응답을 잃어 실제 값을 모를 때 예약액으로 확정한다 — 카운터는 `holds`
    만큼, 버킷은 `amounts`·`bucket_date` 대로 요청 수와 `estimated_cost_usd` 를 올린다(토큰은 상한
    추정이라 버킷 토큰에 더하지 않는다). 바깥 `atomic` 안에서 불러도 된다.
    """
    _own(reservation)
    if min(usage.input, usage.output, usage.cached) < 0:
        raise validation.invalid("usage", "invalid", "토큰은 0 이상")
    with lock_to_transient(), transaction.atomic():
        if not RESERVATIONS.transition(
            UsageReservation.objects, reservation.id, "settle", closed_at=now()
        ):
            return False
        row = _locked(reservation.id)
        amounts = Amounts.from_json(row.amounts)
        holds = _holds(row)
        if charge_reserved:
            for entry in holds:
                _move(entry, used=int(entry["amount"]))
            _charge_bucket(row, amounts)
        else:
            unit = price_by_name(row.model)
            spent = None if unit is None else cost(unit, usage)
            micro_spent = None if spent is None else micro(spent)
            for entry in holds:
                _move(entry, used=_actual(entry, amounts, usage, micro_spent))
            _settle_bucket(row, amounts, usage, spent)
        counters.warn_settled(holds)
    return True


def _bucket_key(row: UsageReservation) -> dict[str, object]:
    return {
        "date": row.bucket_date,
        "subject": row.subject,
        "call_type": row.call_type,
        "model": row.model,
    }


def _settle_bucket(row: UsageReservation, amounts: Amounts, usage: Usage, spent: Any) -> None:
    deltas: dict[str, Any] = {
        "requests": amounts.requests,
        "input_tokens": usage.input,
        "output_tokens": usage.output,
        "cached_tokens": usage.cached,
    }
    if spent is None:
        deltas["unpriced_requests"] = amounts.requests
    else:
        deltas["cost_usd"] = spent
    add(UsageBucket, _bucket_key(row), deltas)
    exporting.emit(
        kind="settle",
        day=row.bucket_date,
        call_type=row.call_type,
        model=row.model,
        subject=row.subject,
        requests=amounts.requests,
        usage=usage,
        cost_usd=spent,
    )


def _charge_bucket(row: UsageReservation, amounts: Amounts) -> None:
    """예약액으로 확정한 호출 — 요청 수와 `estimated_cost_usd` 만(토큰은 더하지 않는다)."""
    add(
        UsageBucket,
        _bucket_key(row),
        {
            "requests": amounts.requests,
            "estimated_cost_usd": Amounts.from_json(row.amounts).cost_usd,
        },
    )


def release(reservation: Reservation) -> bool:
    """아무것도 쓰지 않았다(요청이 나가지 않음) — 잡은 양을 전액 돌려준다. 버킷에는 쓰지 않는다.
    이미 끝난 예약이면 아무것도 안 하고 `False`. 바깥 `atomic` 안에서 불러도 된다."""
    _own(reservation)
    with lock_to_transient(), transaction.atomic():
        if not RESERVATIONS.transition(
            UsageReservation.objects, reservation.id, "release", closed_at=now()
        ):
            return False
        for entry in _holds(_locked(reservation.id)):
            _move(entry, used=0)
    return True


@dataclass(frozen=True, slots=True)
class Mismatch:
    """카운터 `reserved` 와 열린 예약의 `holds` 합이 다른 카운터 하나."""

    rule: str
    scope: str
    window: str
    counter: int
    reservations: int


@dataclass(frozen=True, slots=True)
class ExpireReport:
    """`expire` 한 회차의 결과 — 확정·미룸(교착)·실패(받는 쪽 오류) 수와 어긋남."""

    expired: int = 0
    skipped: int = 0
    failed: int = 0
    mismatches: tuple[Mismatch, ...] = ()


def expire(*, limit: int = EXPIRE_BATCH) -> ExpireReport:
    """문맥 테넌트에서 시한(`expires_at`)이 지난 열린 예약을 예약액으로 확정한다 — 카운터 `used +=
    holds`, 버킷은 `amounts`·`bucket_date` 대로 요청 수·`estimated_cost_usd`(규칙이 없어 `holds` 가
    비어도 같다), 동기 신호 `usage.reservation.expired`, 운영 로그. 한도 검사는 없다.
    끝에 카운터와 열린 예약을 대조해 어긋나면 운영 알림만 낸다(자동으로 고치지 않는다).

    예약 하나가 한 트랜잭션이다 — 교착은 그 예약만 미루고(`skipped`), 신호를 받는 쪽의 오류는 그
    예약의 확정을 롤백하고 `failed` 로 센다(다음 회차가 다시 한다).
    """
    due = list(
        UsageReservation.objects.filter(status=_S.OPEN, expires_at__lte=now())
        .order_by("expires_at", "pk")
        .values_list("pk", flat=True)[:limit]
    )
    expired = skipped = failed = 0
    for pk in due:
        try:
            expired += _expire_one(pk)
        except Transient:
            skipped += 1
        except Exception:
            failed += 1
            ops_log.exception("사용량 예약 만료 확정 실패 reservation=%s", pk)
    return ExpireReport(expired, skipped, failed, tuple(reconcile()))


def _expire_one(reservation_id: int) -> int:
    with lock_to_transient(), transaction.atomic():
        moved = RESERVATIONS.transition(
            UsageReservation.objects, reservation_id, "expire", closed_at=now()
        )
        if not moved:  # 그새 정산·해제가 닫았다 — 정산이 이긴 것이다
            return 0
        row = _locked(reservation_id)
        amounts = Amounts.from_json(row.amounts)
        holds = _holds(row)
        for entry in holds:
            _move(entry, used=int(entry["amount"]))
        _charge_bucket(row, amounts)
        counters.warn_settled(holds)
        reservation_expired.send(
            sender=UsageReservation,
            tenant_id=str(row.tenant_id),
            reservation=row.pk,
            call_type=row.call_type,
            model=row.model,
            subject=row.subject,
            amounts=row.amounts,
        )
        ops_log.warning(
            "사용량 예약 만료 — 예약액으로 확정 reservation=%s call_type=%s model=%s",
            row.pk,
            row.call_type,
            row.model,
        )
    return 1


def _reserved_view() -> dict[tuple[str, str, str], tuple[int, int]]:
    """카운터 키 → (카운터 `reserved`, 열린 예약 `holds` 합) — 어느 한쪽이라도 0 이 아닌 키만."""
    held: dict[tuple[str, str, str], int] = defaultdict(int)
    open_rows = UsageReservation.objects.filter(status=_S.OPEN).values_list("holds", flat=True)
    for holds in open_rows.iterator():
        for entry in holds:
            held[(entry["rule"], entry["scope"], entry["window"])] += int(entry["amount"])
    stored = {
        (rule, scope, window): reserved
        for rule, scope, window, reserved in UsageCounter.objects.exclude(reserved=0).values_list(
            "rule_key", "scope_key", "window_key", "reserved"
        )
    }
    keys = set(held) | set(stored)
    return {key: (stored.get(key, 0), held.get(key, 0)) for key in keys}


def reconcile() -> list[Mismatch]:
    """카운터 `reserved` 와 열린 예약의 합이 어긋난 카운터를 찾아 운영 알림을 낸다(고치지 않는다).

    읽기가 둘이라(예약 · 카운터) 그 사이 `reserve` 가 커밋되면 한 번은 어긋나 보인다 — 두 번 읽어
    **두 번 다 같은 값으로 어긋난** 것만 센다."""
    first = {key: pair for key, pair in _reserved_view().items() if pair[0] != pair[1]}
    if not first:
        return []
    again = _reserved_view()
    found = sorted(
        (key for key, pair in first.items() if again.get(key) == pair),
        key=lambda key: key,
    )
    result = [Mismatch(*key, *first[key]) for key in found]
    for item in result[:MISMATCH_SHOWN]:
        ops_log.error(
            "사용량 카운터 reserved 가 열린 예약과 다르다 rule=%s scope=%s window=%s "
            "counter=%s reservations=%s",
            item.rule,
            item.scope,
            item.window,
            item.counter,
            item.reservations,
        )
    return result


def prune(*, at: datetime | None = None) -> int:
    """창이 끝난 지 2일 넘은 카운터 중 열린 예약이 없는 것(`reserved = 0`)을 지운다 — 누적 창(끝
    없음)과 버킷은 지우지 않는다. 지운 행 수."""
    cutoff = (at or now()) - PRUNE_AFTER
    rows = UsageCounter.objects.filter(window_end__isnull=False, window_end__lt=cutoff, reserved=0)
    deleted, _ = rows.delete()
    return deleted
