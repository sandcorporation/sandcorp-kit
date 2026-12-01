"""설정·비용·월 예산(spec/modules/ai.md 「설정」「비용」).

`SANDCORP_KIT["AI"]`:

    "ROUTES": {"summary.daily": ["anthropic:claude-…", "openai:gpt-…"]},  # 앞이 기본, 뒤는 대체
    "PRICES": {"anthropic:claude-…": {"input": 3, "output": 15, "cached": 0.3}},  # USD / 100만 토큰
    "KRW_PER_USD": 1400,
    "MONTHLY_LIMIT_KRW": 50000,  # 테넌트별 달 한도
    "BUDGET_TZ": "Asia/Seoul",   # 달 경계
    "MAX_TOKENS": 1024,          # 프롬프트 판에 없을 때
    "STORE_INPUT": False,        # 입력 원문 저장(기본은 해시만)
    "PROVIDERS": {"anthropic": {"API_KEY": "…", "BASE_URL": "…"}, "openai": {…}},
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import ROUND_CEILING, Decimal
from typing import Any, cast
from zoneinfo import ZoneInfo

from django.db import IntegrityError, transaction
from django.db.models import F, Q

from sandcorp_kit.ai.models import AiBudget, AiRun
from sandcorp_kit.ai.providers import JSON, LlmRequest, Usage
from sandcorp_kit.ai.signals import run_completed
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import current_tenant
from sandcorp_kit.core.errors import NeedsHuman
from sandcorp_kit.core.events import emit
from sandcorp_kit.core.scoped import scoped_update
from sandcorp_kit.core.transitions import ANY, DONE, FAILED, OPEN, Edge, StateMachine

# 15분 넘게 정산 안 된 예약은 워커가 최대 비용으로 확정한다.
STALE_AFTER = timedelta(minutes=15)
_PER = Decimal(1_000_000)
_STEP = Decimal("0.0001")


class AiNotConfigured(NeedsHuman):
    code = "ai_not_configured"
    status = 500


def ai_settings() -> Mapping[str, object]:
    from sandcorp_kit.core.conf import kit_settings

    return cast(Mapping[str, object], kit_settings().get("AI", {}))


@dataclass(frozen=True, slots=True)
class Target:
    provider: str
    model: str

    @property
    def key(self) -> str:
        return f"{self.provider}:{self.model}"


def route(purpose: str) -> list[Target]:
    """용도 → [기본, 대체…]. 용도 `a.b` 가 없으면 `a` 를 찾는다."""
    routes = cast(Mapping[str, Sequence[str]], ai_settings().get("ROUTES", {}))
    names = routes.get(purpose) or routes.get(purpose.split(".", 1)[0])
    if not names:
        raise AiNotConfigured(f"AI 용도 경로가 없다: {purpose}")
    targets = []
    for name in names:
        provider, _, model = name.partition(":")
        targets.append(Target(provider, model))
    return targets


@dataclass(frozen=True, slots=True)
class Price:
    """USD / 100만 토큰."""

    input: Decimal
    output: Decimal
    cached: Decimal


def price(target: Target) -> Price:
    prices = cast(Mapping[str, Mapping[str, float | int | str]], ai_settings().get("PRICES", {}))
    row = prices.get(target.key)
    if row is None:
        raise AiNotConfigured(f"모델 단가가 없다: {target.key}")
    return Price(
        Decimal(str(row["input"])),
        Decimal(str(row["output"])),
        Decimal(str(row.get("cached", row["input"]))),
    )


def krw_per_usd() -> Decimal:
    return Decimal(str(ai_settings().get("KRW_PER_USD", 1400)))


def monthly_limit() -> Decimal:
    return Decimal(str(ai_settings().get("MONTHLY_LIMIT_KRW", 50000)))


def cost(target_price: Price, usage: Usage, fx: Decimal) -> Decimal:
    """usage 의 원화 비용. 0.0001원 단위로 올린다."""
    usd = (
        usage.input * target_price.input
        + usage.output * target_price.output
        + usage.cached * target_price.cached
    ) / _PER
    return (usd * fx).quantize(_STEP, rounding=ROUND_CEILING)


def estimate_input_tokens(request: LlmRequest) -> int:
    """입력 토큰 상한 추정 — UTF-8 바이트 ÷ 2(올림).

    한글 한 자 1.5, 영문 한 자 0.5 토큰으로 넉넉히 잡는다.
    """
    text = request.system + "".join(m.content for m in request.messages)
    if request.response_schema is not None:
        text += str(request.response_schema) + " " * 80
    for tool in request.tools:
        text += tool.name + tool.description + str(tool.input_schema)
    return math.ceil(len(text.encode()) / 2)


def max_cost(target_price: Price, request: LlmRequest, fx: Decimal) -> Decimal:
    """예약액 = 입력 추정 × 입력 단가 + max_tokens × 출력 단가."""
    return cost(
        target_price, Usage(input=estimate_input_tokens(request), output=request.max_tokens), fx
    )


def month_of(at: datetime) -> str:
    tz = ZoneInfo(str(ai_settings().get("BUDGET_TZ", "Asia/Seoul")))
    return at.astimezone(tz).strftime("%Y-%m")


def _ensure_budget(month: str) -> None:
    """달 행을 만든다 — 잠그는 트랜잭션 밖에서(새 행 삽입이 긴 트랜잭션에 걸리지 않게)."""
    if AiBudget.objects.filter(month=month).exists():
        return
    try:
        with transaction.atomic():
            AiBudget.objects.create(tenant=current_tenant(), month=month)
    except IntegrityError:
        pass  # 동시에 다른 호출이 만들었다


def _locked_budget(month: str) -> AiBudget:
    return AiBudget.objects.select_for_update().get(month=month)


_S = AiRun.Status
# 상태 전이표(M0.2 ②). 임대 없음 — 정산 조건은 지금 그대로 `settled_at IS NULL` 뿐(상태 조건 없음).
AI_RUNS = StateMachine(
    AiRun,
    kinds={
        _S.PENDING: OPEN,
        _S.OK: DONE,
        _S.REFUSED: FAILED,
        _S.ERROR: FAILED,
        _S.BUDGET_EXCEEDED: FAILED,
    },
    initial={_S.PENDING, _S.BUDGET_EXCEEDED},
    edges={
        "settle_ok": Edge(ANY, _S.OK),
        "settle_refused": Edge(ANY, _S.REFUSED),
        "settle_error": Edge(ANY, _S.ERROR),
    },
)


def _completed(run: AiRun) -> None:
    """`ai.run.completed` — 정산(또는 한도 거부) 트랜잭션 안, 커밋 전."""
    emit(
        "ai.run.completed",
        payload={"run": run.pk},
        aggregate=run,
        signal=run_completed,
        sender=AiRun,
        signal_kwargs={"run": run},
    )


def reserve(run: AiRun, amount: Decimal) -> AiRun:
    """예약하거나 `budget_exceeded` 로 남긴다. `run` 은 아직 저장 전이다."""
    _ensure_budget(run.month)
    with transaction.atomic():
        budget = _locked_budget(run.month)
        if budget.spent + budget.reserved + amount > monthly_limit():
            AI_RUNS.check_initial(_S.BUDGET_EXCEEDED, run)
            run.settled_at = now()
            run.save(force_insert=True)
            _completed(run)
            return run
        scoped_update(AiBudget.objects.filter(pk=budget.pk), reserved=F("reserved") + amount)
        run.reserved_krw = amount
        AI_RUNS.check_initial(_S.PENDING, run)
        run.save(force_insert=True)
    return run


def settle(
    run: AiRun,
    amount: Decimal,
    status: str,
    *,
    usage: Usage | None = None,
    output: JSON = None,
    latency_ms: int = 0,
    error: str = "",
    error_code: str = "",
) -> bool:
    """예약을 풀고 실제 비용을 예약한 달에 더한다. 이미 정산됐으면 아무것도 안 하고 거짓."""
    _ensure_budget(run.month)
    with transaction.atomic():
        budget = _locked_budget(run.month)
        edge = f"settle_{status}"  # 없는 도착 상태면 KitConfigError(간선 없음)
        values: dict[str, Any] = {  # Any: transition(**fields) 의 guard 키워드와 겹치지 않게
            "cost_krw": amount,
            "settled_at": now(),
            "latency_ms": latency_ms,
            "error": error[:2000],
            "error_code": error_code,
        }
        if usage is not None:
            values["usage"] = usage.as_json()
        if output is not None:
            values["output"] = output
        guard = Q(settled_at__isnull=True)
        if AI_RUNS.transition(AiRun.objects, run.pk, edge, guard=guard, **values) == 0:
            return False
        scoped_update(
            AiBudget.objects.filter(pk=budget.pk),
            reserved=F("reserved") - run.reserved_krw,
            spent=F("spent") + amount,
        )
        run.refresh_from_db()
        _completed(run)
    return True


def settle_stale() -> int:
    """15분 넘게 정산 안 된 예약(호출 중 죽은 프로세스)을 최대 비용(예약액)으로 확정한다."""
    done = 0
    stale = AiRun.objects.filter(
        settled_at__isnull=True,
        status=AiRun.Status.PENDING,
        created_at__lt=now() - STALE_AFTER,
    ).order_by("created_at")
    for run in stale:
        if settle(run, run.reserved_krw, AiRun.Status.ERROR, error="unsettled: 예약 시한 초과"):
            done += 1
    return done
