"""ai 의 원화(KRW) 데이터를 USD 로 옮기는 이전 — `kit_ai.0007_usage_from_ai`(앞·되돌림)와
`kit_ai.0008_drop_krw` 의 가드가 쓴다(design.md M5 「M17 합침」).

**멈춘 배포 전용**이다. 옛 코드가 쓰기를 멈추고 pending 이 배출된 뒤 `migrate` 가 돈다.
마이그레이션이 넘기는 이력 모델(`apps`)로만 읽고 쓴다(현재 모델·`TenantScoped` 검사를
거치지 않는다).

- 환산 비율은 이전을 시작할 때 한 번 정해 테넌트마다 `UsageMigration` 행에 저장하고, 재개·되돌림은
  저장된 값만 쓴다(설정을 다시 읽어 바꾸지 않는다).
- 가드는 쓰기 전에 전부 확인하고 걸리면 `RuntimeError` — 아무 표도 바뀌지 않는다.
- 옛 쓰기 지문(`fingerprint`)을 시작 때 저장하고 `kit_ai.0008` 이 지우기 직전에 다시 잰다. 어긋나면
  상태를 `aborted` 로 적고 멈춘다 — 자동 복구는 없다(쓰기를 멈춘 뒤 뜬 덤프로 되돌려 처음부터).
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime
from decimal import ROUND_CEILING, Decimal, InvalidOperation
from typing import Any

from django.apps.registry import Apps
from django.db import transaction
from django.db.models import Count, Q, Sum

from sandcorp_kit.core.clock import now
from sandcorp_kit.core.conf import kit_settings
from sandcorp_kit.core.errors import KitConfigError
from sandcorp_kit.usage.conf import usage_settings
from sandcorp_kit.usage.context import NONE_KEY
from sandcorp_kit.usage.windows import MONTH, window_of

NAME = "from_ai"
RULE_KEY = "ai.monthly.cost"
CALL_PREFIX = "ai."
MICRO = 1_000_000
CHUNK = 1000
USD_QUANT = Decimal("0.000001")
KRW_QUANT = Decimal("0.0001")
# KRW 4자리 한 단계(0.0001)가 1 마이크로달러(0.000001) 이하가 되는 환율 — 이보다 낮으면 왕복의
# 「행당 최대 1 마이크로달러 올림」 계약이 깨진다.
MIN_RATIO = Decimal(100)  # = KRW_QUANT ÷ USD_QUANT
SETTING = "MIGRATE_KRW_PER_USD"

# Any: 마이그레이션 이력 모델(`apps.get_model`) — 정적 타입이 없다.
type _Model = Any


def _model(apps: Apps, label: str, name: str) -> _Model:
    """이력 모델 — 이름을 값으로 넘겨 정적 검사기가 현재 모델에서 찾지 않게 한다(옛 `AiBudget` 은
    현재 모델에 없다)."""
    return apps.get_model(label, name)


def installed(apps: Apps) -> bool:
    """`kit_ai` 가 이 상태에 있는가(없으면 ④ 는 아무 일도 하지 않는다)."""
    try:
        _model(apps, "kit_ai", "AiRun")
        _model(apps, "kit_ai", "AiBudget")
    except LookupError:
        return False
    return True


class _Models:
    def __init__(self, apps: Apps, db: str) -> None:
        self.db = db
        self.runs = _model(apps, "kit_ai", "AiRun")
        self.budgets = _model(apps, "kit_ai", "AiBudget")
        self.counters = _model(apps, "kit_usage", "UsageCounter")
        self.reservations = _model(apps, "kit_usage", "UsageReservation")
        self.states = _model(apps, "kit_usage", "UsageMigration")

    def q(self, model: _Model) -> Any:  # Any: QuerySet 이력 모델
        return model._default_manager.using(self.db)  # check_tenancy: allow — 이력 모델 이전


def _ceil(value: Decimal, quant: Decimal) -> Decimal:
    return value.quantize(quant, rounding=ROUND_CEILING)


def _ratio_setting() -> object | None:
    """`USAGE["MIGRATE_KRW_PER_USD"]` 가 먼저, 없으면 **명시된** `AI["KRW_PER_USD"]`.
    코드의 기본값은 쓰지 않는다."""
    value = usage_settings().get(SETTING)
    if value is None:
        ai = kit_settings().get("AI", {})
        value = ai.get("KRW_PER_USD") if isinstance(ai, dict) else None
    return value


def _parse_ratio(value: object) -> Decimal | None:
    """0 보다 큰 유한 수, 소수 6자리까지(저장 칸). 아니면 `None`."""
    if isinstance(value, bool) or not isinstance(value, int | float | str | Decimal):
        return None
    try:
        ratio = Decimal(str(value))
    except InvalidOperation:
        return None
    if not ratio.is_finite() or ratio <= 0 or ratio != ratio.quantize(USD_QUANT):
        return None
    return ratio


def _checked_ratio(setting: object | None) -> Decimal | None:
    """설정값을 읽고 하한 밑이면 `KitConfigError` — 이전을 시작하기 전이라 아무것도 쓰지 않았다."""
    parsed = _parse_ratio(setting) if setting is not None else None
    if parsed is not None and parsed < MIN_RATIO:
        raise KitConfigError(
            f"USAGE['{SETTING}'] 는 {MIN_RATIO} 이상이어야 한다(KRW 4자리 한 단계가 1 마이크로달러"
            f"를 넘으면 되돌림 왕복의 올림이 행당 1 마이크로달러를 넘는다): {setting!r}"
        )
    return parsed


def _stop(message: str) -> RuntimeError:
    return RuntimeError(f"kit_usage 이전(ai → USD): {message}")


def _stored_ratio(states: Iterable[_Model]) -> Decimal | None:
    ratios = {state.ratio for state in states}
    if len(ratios) > 1:
        raise _stop(f"이전 상태 행의 비율이 서로 다르다: {sorted(ratios)}")
    return next(iter(ratios), None)


def _movable_runs(m: _Models) -> Any:  # Any: QuerySet
    return m.q(m.runs).exclude(cost_krw=0, reserved_krw=0)


def _movable_count(m: _Models) -> int:
    return int(m.q(m.budgets).count() + _movable_runs(m).count())


def _month_end(month: str) -> datetime:
    try:
        year, number = int(month[:4]), int(month[5:7])
        if month[4] != "-" or len(month) != 7:
            raise ValueError(month)
        return window_of(MONTH, datetime(year, number, 15, 12, tzinfo=UTC)).end or now()
    except ValueError as error:
        raise _stop(f"AiBudget.month 이 YYYY-MM 이 아니다: {month!r}") from error


def _decimal_text(value: Decimal | None, quant: Decimal) -> str:
    return str(_ceil(value or Decimal(0), quant))


def fingerprint(m: _Models, tenant_id: int) -> dict[str, object]:
    """옛 쓰기 지문 — 새 코드는 옛 칸(`cost_krw`·`reserved_krw`·`AiBudget`)을 쓰지 않으므로
    옛 writer 만 이 값을 바꾼다."""
    runs = (
        m.q(m.runs)
        .filter(tenant_id=tenant_id)
        .aggregate(
            rows=Count("pk"),
            nonzero=Count("pk", filter=~Q(cost_krw=0, reserved_krw=0)),
            cost=Sum("cost_krw"),
            reserved=Sum("reserved_krw"),
        )
    )
    budgets = (
        m.q(m.budgets)
        .filter(tenant_id=tenant_id)
        .aggregate(rows=Count("pk"), spent=Sum("spent"), reserved=Sum("reserved"))
    )
    return {
        "run_rows": runs["rows"],
        "run_nonzero": runs["nonzero"],
        "run_cost_krw": _decimal_text(runs["cost"], KRW_QUANT),
        "run_reserved_krw": _decimal_text(runs["reserved"], KRW_QUANT),
        "budget_rows": budgets["rows"],
        "budget_spent": _decimal_text(budgets["spent"], KRW_QUANT),
        "budget_reserved": _decimal_text(budgets["reserved"], KRW_QUANT),
    }


def _old_pending(m: _Models) -> tuple[int, int]:
    """(`status=pending AND settled_at IS NULL` 인 AiRun 수, `reserved ≠ 0` 인 AiBudget 수)."""
    pending = m.q(m.runs).filter(status="pending", settled_at__isnull=True).count()
    reserved = m.q(m.budgets).exclude(reserved=0).count()
    return int(pending), int(reserved)


# ── 앞 방향(④) ───────────────────────────────────────────────────────────────


def forward(apps: Apps, schema_editor: Any) -> None:  # Any: 마이그레이션 SchemaEditor
    if not installed(apps):
        return
    m = _Models(apps, schema_editor.connection.alias)
    states = {state.tenant_id: state for state in m.q(m.states).filter(name=NAME)}
    for state in states.values():
        if state.status == "aborted":
            raise _stop(
                f"테넌트 {state.tenant_id} 의 이전이 aborted 로 멈춰 있다({state.reason}) — "
                "쓰기를 멈춘 뒤 migrate 앞에 뜬 DB 덤프로 되돌려 처음부터 다시 한다"
            )
    movable = _movable_count(m)
    resuming = any(state.status == "copying" for state in states.values())
    if movable == 0 and not resuming:
        return  # 새 설치·AI 를 안 쓴 설치 — 비율 없이 지나간다
    pending, reserved = _old_pending(m)
    if pending or reserved:
        raise _stop(
            f"옛 pending 예약이 있다(pending AiRun {pending}행, 예약이 0 이 아닌 AiBudget "
            f"{reserved}행) — 옛 writer 를 멈추고 정산·정리한 뒤 다시 migrate 한다"
        )
    foreign = m.q(m.counters).filter(rule_key=RULE_KEY).exclude(tenant_id__in=list(states)).count()
    if foreign:
        raise _stop(
            f"대상 카운터 {RULE_KEY} {foreign}행이 이미 있다 — 새 코드가 이미 돈 것이다"
            "(롤링 이전은 지원하지 않는다)"
        )
    ratio = _decide_ratio(states.values(), movable)
    tenants = _tenants_with_rows(m) - set(states)
    _begin(m, tenants, ratio)
    states = {state.tenant_id: state for state in m.q(m.states).filter(name=NAME)}
    todo = [state for state in states.values() if state.status == "copying"]
    _copy_runs(m, [state.tenant_id for state in todo], ratio)
    for state in todo:
        _copy_budgets(m, state, ratio)


def _decide_ratio(states: Iterable[_Model], movable: int) -> Decimal:
    stored = _stored_ratio(states)
    setting = _ratio_setting()
    parsed = _checked_ratio(setting)
    if stored is not None:
        if setting is not None and parsed != stored:
            raise _stop(
                f"설정의 비율 {setting!r} 이 저장된 {stored} 와 다르다 — 설정을 저장된 값으로 "
                "되돌려 재개하거나, 이전을 되돌린 뒤 새 비율로 다시 한다"
            )
        return stored
    if setting is None:
        raise _stop(f"옛 ai 데이터 {movable}행을 옮기려면 USAGE['{SETTING}'] 가 필요하다")
    if parsed is None:
        raise _stop(f"USAGE['{SETTING}'] 는 0 보다 큰 수(소수 6자리까지)여야 한다: {setting!r}")
    return parsed


def _tenants_with_rows(m: _Models) -> set[int]:
    found = set(m.q(m.runs).values_list("tenant_id", flat=True).distinct())
    found |= set(m.q(m.budgets).values_list("tenant_id", flat=True).distinct())
    return found


def _begin(m: _Models, tenants: set[int], ratio: Decimal) -> None:
    """ⓑ 테넌트마다 상태 행(`copying`·비율·옛 쓰기 지문) — 쓰기 전에 모두 커밋한다."""
    with transaction.atomic(using=m.db):
        for tenant_id in sorted(tenants):
            m.q(m.states).create(
                tenant_id=tenant_id,
                name=NAME,
                status="copying",
                ratio=ratio,
                fingerprint=fingerprint(m, tenant_id),
                updated_at=now(),
            )  # transitions: not-target UsageMigration — 이전 진행 표


def _copy_runs(m: _Models, tenant_ids: list[int], ratio: Decimal) -> None:
    """ⓒ `AiRun.cost_usd = ceil6(cost_krw / 비율)` — 비어 있는(`cost_usd = 0`) 행만, 행마다
    `UPDATE … WHERE pk AND cost_usd = 0`. 값은 Python `Decimal` 로 계산한다."""
    base = m.q(m.runs).filter(tenant_id__in=tenant_ids, cost_krw__gt=0, cost_usd=0)
    last = ""
    while True:
        batch = list(base.filter(pk__gt=last).order_by("pk").values_list("pk", "cost_krw")[:CHUNK])
        if not batch:
            return
        with transaction.atomic(using=m.db):
            for pk, krw in batch:
                m.q(m.runs).filter(pk=pk, cost_usd=0).update(
                    cost_usd=_ceil(Decimal(krw) / ratio, USD_QUANT)
                )
        last = batch[-1][0]


def _copy_budgets(m: _Models, state: _Model, ratio: Decimal) -> None:
    """ⓓ `AiBudget(테넌트, 월)` 마다 카운터 — 이미 있으면(재개) 덮지 않는다. ⓔ 상태를 `done` 으로"""
    with transaction.atomic(using=m.db):
        for budget in m.q(m.budgets).filter(tenant_id=state.tenant_id).order_by("month"):
            used = int(_ceil(Decimal(budget.spent) / ratio, USD_QUANT) * MICRO)
            m.q(m.counters).get_or_create(
                tenant_id=state.tenant_id,
                rule_key=RULE_KEY,
                scope_key=NONE_KEY,
                window_key=budget.month,
                defaults={
                    "used": used,
                    "reserved": 0,
                    "window_end": _month_end(budget.month),
                    "warned_at": None,
                },
            )
        m.q(m.states).filter(pk=state.pk).update(
            status="done", updated_at=now()
        )  # transitions: not-target UsageMigration — 이전 진행 표


# ── 되돌림(④ 뒤 방향) ────────────────────────────────────────────────────────


def backward(apps: Apps, schema_editor: Any) -> None:  # Any: 마이그레이션 SchemaEditor
    if not installed(apps):
        return
    m = _Models(apps, schema_editor.connection.alias)
    states = list(m.q(m.states).filter(name=NAME))
    counters = m.q(m.counters).filter(rule_key=RULE_KEY)
    to_krw = m.q(m.runs).filter(cost_krw=0, cost_usd__gt=0)
    ratio = _backward_ratio(states, bool(counters.exists() or to_krw.exists()))
    open_ai = m.q(m.reservations).filter(status="open", call_type__startswith=CALL_PREFIX).count()
    if open_ai:
        raise _stop(
            f"열린 ai 예약 {open_ai}건이 있다(진행 중 호출) — `kit_usage expire` 로 비운 뒤 다시"
        )
    months = [(c.tenant_id, c.window_key) for c in counters.filter(scope_key=NONE_KEY)]
    clash = sum(
        m.q(m.budgets).filter(tenant_id=tenant_id, month=month).exists()
        for tenant_id, month in months
    )
    if clash:
        raise _stop(f"같은 (테넌트, 월) AiBudget 행 {clash}개가 이미 있다 — 덮지 않고 멈춘다")
    with transaction.atomic(using=m.db):
        if ratio is not None:
            _runs_to_krw(m, ratio)
            for counter in counters.filter(scope_key=NONE_KEY).order_by("tenant_id", "window_key"):
                spent = _ceil(Decimal(counter.used).scaleb(-6) * ratio, KRW_QUANT)
                m.q(m.budgets).create(
                    tenant_id=counter.tenant_id, month=counter.window_key, spent=spent, reserved=0
                )
        # 옮긴 것만 지운다 — 다른 규칙의 카운터·예약은 그대로
        runs = m.q(m.runs).filter(usage_reservation__isnull=False)
        runs.update(usage_reservation=None)  # check_tenancy: allow — 이력 모델 이전
        m.q(m.reservations).filter(call_type__startswith=CALL_PREFIX).delete()
        counters.delete()
        m.q(m.states).filter(name=NAME).delete()


def _backward_ratio(states: list[_Model], has_values: bool) -> Decimal | None:
    stored = _stored_ratio(states)
    setting = _ratio_setting()
    parsed = _checked_ratio(setting)
    if stored is not None:
        if setting is not None and parsed != stored:
            raise _stop(
                f"설정의 비율 {setting!r} 이 저장된 {stored} 와 다르다 — 설정을 저장된 값으로 "
                "되돌린 뒤 다시 한다"
            )
        return stored
    if not has_values:
        return None
    if parsed is None:
        raise _stop(f"이전 상태 행이 없는 되돌림은 USAGE['{SETTING}'] 가 필요하다: {setting!r}")
    return parsed


def _runs_to_krw(m: _Models, ratio: Decimal) -> None:
    """`AiRun.cost_krw = ceil4(cost_usd × 비율)` — `cost_krw = 0 AND cost_usd > 0` 일 때만."""
    base = m.q(m.runs).filter(cost_krw=0, cost_usd__gt=0)
    last = ""
    while True:
        batch = list(base.filter(pk__gt=last).order_by("pk").values_list("pk", "cost_usd")[:CHUNK])
        if not batch:
            return
        for pk, usd in batch:
            m.q(m.runs).filter(pk=pk, cost_krw=0).update(
                cost_krw=_ceil(Decimal(usd) * ratio, KRW_QUANT)
            )
        last = batch[-1][0]


# ── `kit_ai.0008_drop_krw` 의 가드 ──────────────────────────────────────────


def drop_guard(apps: Apps, schema_editor: Any) -> None:  # Any: 마이그레이션 SchemaEditor
    """옛 칸·표를 지우기 전 검사. 쓰기는 지문 불일치 때 `aborted` 를 적는 것뿐이다."""
    m = _Models(apps, schema_editor.connection.alias)
    states = list(m.q(m.states).filter(name=NAME))
    for state in states:
        if state.status == "aborted":
            raise _stop(
                f"이전이 aborted 로 멈춰 있다({state.reason}) — 쓰기를 멈춘 뒤 migrate 앞에 뜬 DB "
                "덤프로 되돌리고 처음부터 다시 한다. 아무것도 지우지 않았다"
            )
    unfinished = [state.tenant_id for state in states if state.status != "done"]
    if unfinished:
        raise _stop(f"이전이 끝나지 않은 테넌트 {unfinished} — kit_usage 를 다시 migrate 한다")
    pending, reserved = _old_pending(m)
    changed = [
        state.tenant_id for state in states if fingerprint(m, state.tenant_id) != state.fingerprint
    ]
    if pending or reserved or changed:
        reason = (
            f"이전 뒤 옛 쓰기 흔적: pending AiRun {pending}행·예약이 0 이 아닌 AiBudget "
            f"{reserved}행·지문이 달라진 테넌트 {changed}"
        )
        if states:
            with transaction.atomic(using=m.db):
                m.q(m.states).filter(name=NAME).update(
                    status="aborted", reason=reason, updated_at=now()
                )  # transitions: not-target UsageMigration — 이전 진행 표
        raise _stop(f"{reason} — 아무것도 지우지 않았다. 이전을 aborted 로 적었다(자동 복구 없음)")
    unfilled = m.q(m.runs).filter(cost_krw__gt=0, cost_usd=0).count()
    unmatched = sum(
        not m.q(m.counters)
        .filter(
            tenant_id=budget.tenant_id,
            rule_key=RULE_KEY,
            scope_key=NONE_KEY,
            window_key=budget.month,
        )
        .exists()
        for budget in m.q(m.budgets).all()
    )
    if unfilled or unmatched:
        raise _stop(
            f"cost_usd 가 비어 있는 AiRun {unfilled}행·맞는 카운터가 없는 AiBudget {unmatched}행 — "
            "아무것도 지우지 않았다"
        )
