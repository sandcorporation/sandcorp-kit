"""정산(spec/modules/payments.md 「정산」) — 기간(`SettlementPeriod`)을 열고 닫고, 닫은 뒤에는
조정 줄로만 고친다.

입구(주기 작업 `payments.jobs`·관리 명령·HTTP·데모)는 모두 이 함수들을 부른다.

- 줄은 (기간, 정산 대상)마다 하나다. 매출 = 기간 안에 `paid_at` 이 있는 결제 금액, 환불 = 기간 안에
  `completed_at` 인 완료 환불. 수수료는 `fee_rule`(기본 0), 대상은 `settlement_target`(기본 한 곳).
- 닫기는 두 걸음이다: ① `open → closing`(기간을 고정) ② 기간 행을 잠그고 줄을 새로 쓰고 `closing →
  closed` + 사건. ②에서 죽으면 `closing` 이 남고 소탕 작업이 ②를 다시 한다(줄은 통째로 다시 쓴다).
- 닫은 뒤의 정규 줄·기간은 모델·QuerySet 가드(`PeriodClosed`)가 막는다. 고칠 것은 `adjust`.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from django.db import transaction
from django.db.models import Max, Q

from sandcorp_kit.core.clock import now
from sandcorp_kit.core.conf import kit_settings
from sandcorp_kit.core.context import current_tenant
from sandcorp_kit.core.errors import InvalidArgs, KitConfigError, NotFound
from sandcorp_kit.core.events import declare_event, emit
from sandcorp_kit.core.ext.registry import Registry
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.core.scoped import get_scoped, scoped_bulk_create
from sandcorp_kit.core.transitions import DONE, OPEN, Edge, StateMachine
from sandcorp_kit.payments import trail
from sandcorp_kit.payments.errors import SettlementConflict
from sandcorp_kit.payments.models import Payment, Refund, SettlementLine, SettlementPeriod
from sandcorp_kit.perm.check import require

log = logging.getLogger(__name__)

SETTLEMENT_CLOSED = declare_event("payments.settlement.closed")

SCOPE_SETTLEMENT = "payments.settle"
SCOPE_SETTLEMENT_READ = "payments.settle_read"

DEFAULT_TARGET = "default"
DEFAULT_TZ = "Asia/Seoul"

_S = SettlementPeriod.Status
_K = SettlementLine.Kind

PERIODS = StateMachine(
    SettlementPeriod,
    kinds={_S.OPEN: OPEN, _S.CLOSING: OPEN, _S.CLOSED: DONE},
    initial={_S.OPEN},
    edges={
        "start_closing": Edge({_S.OPEN}, _S.CLOSING),
        "close": Edge({_S.CLOSING}, _S.CLOSED),
    },
)


# --- 확장 지점: 수수료 규칙·정산 대상 분류 ---


@dataclass(frozen=True, slots=True)
class LineDraft:
    """`fee_rule` 이 받는 줄 초안 — 금액은 원(정수)."""

    period: str
    target: str
    payment_count: int
    gross: int
    refunded: int


FeeRule = Callable[[LineDraft], int]
TargetOf = Callable[[Payment], str]

FEE_RULES: Registry[str, FeeRule] = Registry("payments.settlement.fee_rule")
TARGETS: Registry[str, TargetOf] = Registry("payments.settlement.target")


def fee_rule(fn: FeeRule) -> FeeRule:
    """수수료 규칙 등록 — 줄 초안 → 수수료(원, 정수). 하나만 둔다(없으면 0)."""
    FEE_RULES.register("default", fn)
    return fn


def settlement_target(fn: TargetOf) -> TargetOf:
    """정산 대상 분류 등록 — 결제 → 대상 이름(예: 강사·지점). 하나만 둔다(없으면 한 곳)."""
    TARGETS.register("default", fn)
    return fn


def _fee(draft: LineDraft) -> int:
    rule = FEE_RULES.get("default")
    if rule is None:
        return 0
    fee = rule(draft)
    if isinstance(fee, bool) or not isinstance(fee, int):
        raise KitConfigError("fee_rule 은 정수(원)를 돌려줘야 한다")
    return fee


def _target(payment: Payment) -> str:
    classify = TARGETS.get("default")
    if classify is None:
        return DEFAULT_TARGET
    name = classify(payment)
    if not isinstance(name, str) or not name.strip() or len(name) > 191:
        raise KitConfigError("settlement_target 은 1~191자 문자열을 돌려줘야 한다")
    return name


# --- 기간 ---


def _tz() -> ZoneInfo:
    return ZoneInfo(str(kit_settings().get("SETTLEMENT_TZ", DEFAULT_TZ)))


def month_window(year: int, month: int) -> tuple[datetime, datetime]:
    """정산 시간대의 그 달 `[1일 0시, 다음 달 1일 0시)` — UTC 로 돌려준다."""
    tz = _tz()
    start = datetime(year, month, 1, tzinfo=tz)
    end = datetime(year + (month == 12), month % 12 + 1, 1, tzinfo=tz)
    return start.astimezone(UTC), end.astimezone(UTC)


def previous_month(at: datetime) -> tuple[str, datetime, datetime]:
    """`at` 가 속한 달의 지난달 — (key `YYYY-MM`, 시작, 끝)."""
    local = at.astimezone(_tz())
    year, month = (local.year - 1, 12) if local.month == 1 else (local.year, local.month - 1)
    start, end = month_window(year, month)
    return f"{year:04d}-{month:02d}", start, end


def open_period(key: str, starts_at: datetime, ends_at: datetime) -> SettlementPeriod:
    """기간을 연다 — 같은 key·같은 기간이면 그대로(멱등), key 가 같은데 기간이 다르거나 다른
    기간과 겹치면 `SettlementConflict`."""
    if not key.strip() or len(key) > 40 or starts_at.tzinfo is None or ends_at.tzinfo is None:
        raise InvalidArgs("기간 key 와 시간대 있는 시작·끝이 필요하다", fields={"key": ["invalid"]})
    if starts_at >= ends_at:
        raise InvalidArgs("끝이 시작보다 늦어야 한다", fields={"ends_at": ["invalid"]})
    tenant = current_tenant()
    with transaction.atomic():
        # 기간을 여는 일은 테넌트마다 한 줄로 — 겹침 검사와 삽입 사이에 다른 기간이 끼지 못하게
        Tenant.objects.select_for_update().filter(pk=tenant.pk).first()
        existing = SettlementPeriod.objects.filter(key=key).first()
        if existing is not None:
            if existing.starts_at != starts_at or existing.ends_at != ends_at:
                raise SettlementConflict("같은 key 에 다른 기간이 있다", extra={"reason": "bounds"})
            return existing
        overlap = SettlementPeriod.objects.filter(starts_at__lt=ends_at, ends_at__gt=starts_at)
        if overlap.exists():
            raise SettlementConflict("다른 정산 기간과 겹친다", extra={"reason": "overlap"})
        period = SettlementPeriod(key=key, starts_at=starts_at, ends_at=ends_at, created_at=now())
        PERIODS.check_initial(_S.OPEN, period)
        period.save(force_insert=True)
        trail.record(
            "payments.settlement.opened",
            target_type="settlement_period",
            target_id=period.pk,
            changes={"status": ("", period.status)},
            meta={
                "key": key,
                "starts_at": starts_at.isoformat(),
                "ends_at": ends_at.isoformat(),
            },
        )
        return period


def get_period(principal: Principal, period_id: str, *, scope: str) -> SettlementPeriod:
    require(principal, scope)
    try:
        return get_scoped(SettlementPeriod, period_id)
    except SettlementPeriod.DoesNotExist:
        raise NotFound("정산 기간이 없다") from None


# --- 줄 계산 ---


@dataclass(slots=True)
class _Sum:
    count: int = 0
    gross: int = 0
    refunded: int = 0


def _totals(period: SettlementPeriod) -> dict[str, _Sum]:
    sums: dict[str, _Sum] = {}
    paid = Payment.objects.filter(
        paid_at__gte=period.starts_at,
        paid_at__lt=period.ends_at,
        status__in=(
            Payment.Status.PAID,
            Payment.Status.PARTIAL_CANCELLED,
            Payment.Status.CANCELLED,
        ),
    ).order_by("pk")
    for payment in paid.iterator():
        row = sums.setdefault(_target(payment), _Sum())
        row.count += 1
        row.gross += payment.amount
    refunds = (
        Refund.objects.filter(
            status=Refund.Status.COMPLETED,
            completed_at__gte=period.starts_at,
            completed_at__lt=period.ends_at,
        )
        .select_related("payment")
        .order_by("pk")
    )
    for refund in refunds.iterator():
        sums.setdefault(_target(refund.payment), _Sum()).refunded += refund.amount
    return sums


def _drafts(period: SettlementPeriod) -> list[tuple[LineDraft, int]]:
    """대상 이름 순 (초안, 수수료)."""
    out: list[tuple[LineDraft, int]] = []
    for target, row in sorted(_totals(period).items()):
        draft = LineDraft(period.key, target, row.count, row.gross, row.refunded)
        out.append((draft, _fee(draft)))
    return out


# --- 닫기 ---


@dataclass(frozen=True, slots=True)
class CloseReport:
    opened: int = 0
    closed: int = 0
    resumed: int = 0


def _begin_closing(period: SettlementPeriod) -> SettlementPeriod | None:
    """① 기간 고정. 이미 닫혔으면 None."""
    with transaction.atomic():
        row = SettlementPeriod.objects.select_for_update().filter(pk=period.pk).first()
        if row is None:
            raise NotFound("정산 기간이 없다")
        if row.status == _S.CLOSED:
            return None
        if row.status == _S.OPEN:
            at = now()
            PERIODS.transition(
                SettlementPeriod.objects,
                row.pk,
                "start_closing",
                guard=Q(version=row.version),
                version=row.version + 1,
                closing_at=at,
            )
            row.refresh_from_db()
        return row


def close_period(period: SettlementPeriod, *, by: Principal | None = None) -> SettlementPeriod:
    """기간을 닫는다 — 이미 닫혔으면 그대로(멱등). 입구마다 권한은 호출 쪽 몫. `by` 는 사람이 연
    마감의 요청자(감사 meta) — 작업은 비운다(행위자는 감사 문맥의 `system`)."""
    if _begin_closing(period) is None:
        period.refresh_from_db()
        return period
    with transaction.atomic():
        row = SettlementPeriod.objects.select_for_update().filter(pk=period.pk).first()
        if row is None:
            raise NotFound("정산 기간이 없다")
        if row.status == _S.CLOSED:  # 같은 시각에 다른 워커가 먼저 닫았다
            return row
        drafts = _drafts(row)  # 줄 계산 도중 오류면 닫지 않는다(closing 그대로)
        at = now()
        SettlementLine.objects.filter(period=row, kind=_K.REGULAR).delete()  # 앞 시도의 줄
        lines = [
            SettlementLine(
                period=row,
                kind=_K.REGULAR,
                seq=0,
                target=draft.target,
                payment_count=draft.payment_count,
                gross=draft.gross,
                refunded=draft.refunded,
                fee=fee,
                payout=draft.gross - draft.refunded - fee,
                created_at=at,
            )
            for draft, fee in drafts
        ]
        scoped_bulk_create(SettlementLine, lines)
        PERIODS.transition_or_raise(
            SettlementPeriod.objects,
            row.pk,
            "close",
            guard=Q(version=row.version),
            version=row.version + 1,
            closed_at=at,
        )
        trail.record(
            "payments.settlement.closed",
            target_type="settlement_period",
            target_id=row.pk,
            changes={"status": (row.status, _S.CLOSED)},
            meta={
                "key": row.key,
                "lines": len(lines),
                "gross": sum(line.gross for line in lines),
                "refunded": sum(line.refunded for line in lines),
                "fee": sum(line.fee for line in lines),
                "payout": sum(line.payout for line in lines),
                **(trail.by(by) if by is not None else {}),
            },
        )
        emit(
            SETTLEMENT_CLOSED,
            payload={
                "period": row.pk,
                "key": row.key,
                "lines": len(lines),
                "gross": sum(line.gross for line in lines),
                "refunded": sum(line.refunded for line in lines),
                "fee": sum(line.fee for line in lines),
                "payout": sum(line.payout for line in lines),
            },
            aggregate=row,
            event_id=f"{row.pk}:closed",
        )
    row.refresh_from_db()
    return row


def close(principal: Principal, period_id: str) -> SettlementPeriod:
    """사람이 여는 마감(HTTP·관리 화면) — 기간이 끝나기 전에는 닫지 않는다."""
    period = get_period(principal, period_id, scope=SCOPE_SETTLEMENT)
    if period.ends_at > now():
        raise SettlementConflict("기간이 아직 끝나지 않았다", extra={"reason": "state"})
    return close_period(period, by=principal)


def close_due() -> CloseReport:
    """월 마감 작업의 본문 — 지난달 기간을 열고(없으면), 끝난 열린·닫는 중 기간을 모두 닫는다."""
    at = now()
    key, start, end = previous_month(at)
    before = SettlementPeriod.objects.filter(key=key).exists()
    open_period(key, start, end)
    return _sweep(at, opened=0 if before else 1)


def sweep() -> CloseReport:
    """소탕 작업의 본문 — 끝났는데 아직 안 닫힌 기간(닫는 중에 죽은 것 포함)을 닫는다."""
    return _sweep(now(), opened=0)


def _sweep(at: datetime, *, opened: int) -> CloseReport:
    closed = resumed = 0
    stale = SettlementPeriod.objects.filter(
        status__in=(_S.OPEN, _S.CLOSING), ends_at__lte=at
    ).order_by("starts_at", "pk")
    for period in list(stale):
        was_closing = period.status == _S.CLOSING
        done = close_period(period)
        if done.status == _S.CLOSED:
            closed += 1
            resumed += was_closing
    return CloseReport(opened=opened, closed=closed, resumed=resumed)


# --- 조정 ---


def adjust(
    principal: Principal,
    period_id: str,
    *,
    target: str,
    gross: int = 0,
    refunded: int = 0,
    fee: int = 0,
    note: str,
) -> SettlementLine:
    """마감한 기간에 조정 줄을 더한다(정규 줄은 그대로). 금액은 음수도 된다. 지급액은 매출 − 환불 −
    수수료로 계산한다."""
    period = get_period(principal, period_id, scope=SCOPE_SETTLEMENT)
    for name, value in (("gross", gross), ("refunded", refunded), ("fee", fee)):
        if isinstance(value, bool) or not isinstance(value, int):
            raise InvalidArgs(f"{name} 은 정수", fields={name: ["invalid"]})
    if not note.strip() or len(note) > 200:
        raise InvalidArgs("조정 까닭이 필요하다", fields={"note": ["required"]})
    if not target.strip() or len(target) > 191:
        raise InvalidArgs("정산 대상이 필요하다", fields={"target": ["required"]})
    with transaction.atomic():
        row = SettlementPeriod.objects.select_for_update().filter(pk=period.pk).first()
        if row is None:
            raise NotFound("정산 기간이 없다")
        if row.status != _S.CLOSED:
            raise SettlementConflict("조정은 마감한 기간에만 한다", extra={"reason": "state"})
        top = SettlementLine.objects.filter(period=row, target=target).aggregate(n=Max("seq"))["n"]
        line = SettlementLine(
            period=row,
            kind=_K.ADJUSTMENT,
            seq=(top or 0) + 1,
            target=target,
            gross=gross,
            refunded=refunded,
            fee=fee,
            payout=gross - refunded - fee,
            note=note.strip(),
            created_by=principal.user_id or principal.sub,
            created_at=now(),
        )
        line.save()
        trail.record(
            "payments.settlement.adjusted",
            target_type="settlement_period",
            target_id=row.pk,
            changes={"payout": (0, line.payout)},
            meta={
                "target": target,
                "seq": line.seq,
                "gross": gross,
                "refunded": refunded,
                "fee": fee,
                **trail.by(principal),
            },
        )
    return line


def drift(period: SettlementPeriod) -> dict[str, dict[str, int]]:
    """닫은 기간의 줄(정규 + 조정) 합과 지금 다시 계산한 값의 차 — 대상 → {gross, refunded, fee}.
    0 이 아닌 대상만. 닫은 뒤 늦게 확정된 결제·환불을 찾는 용도(고칠 것은 `adjust`)."""
    if period.status != _S.CLOSED:
        raise SettlementConflict("마감한 기간만 비교한다", extra={"reason": "state"})
    booked: dict[str, list[int]] = {}
    for line in SettlementLine.objects.filter(period=period).order_by("target", "seq"):
        row = booked.setdefault(line.target, [0, 0, 0])
        row[0] += line.gross
        row[1] += line.refunded
        row[2] += line.fee
    now_values: dict[str, list[int]] = {
        draft.target: [draft.gross, draft.refunded, fee] for draft, fee in _drafts(period)
    }
    out: dict[str, dict[str, int]] = {}
    for target in sorted(booked.keys() | now_values.keys()):
        have = booked.get(target, [0, 0, 0])
        want = now_values.get(target, [0, 0, 0])
        delta = [w - h for w, h in zip(want, have, strict=True)]
        if any(delta):
            out[target] = {"gross": delta[0], "refunded": delta[1], "fee": delta[2]}
    return out


# --- 읽기 ---


def list_periods(principal: Principal) -> list[SettlementPeriod]:
    require(principal, SCOPE_SETTLEMENT_READ)
    return list(SettlementPeriod.objects.order_by("-starts_at", "pk"))


def lines_of(principal: Principal, period_id: str) -> tuple[SettlementPeriod, list[SettlementLine]]:
    period = get_period(principal, period_id, scope=SCOPE_SETTLEMENT_READ)
    lines = SettlementLine.objects.filter(period=period).order_by("target", "seq")
    return period, list(lines)
