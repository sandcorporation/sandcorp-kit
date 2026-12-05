"""설정·비용·AiRun 정산(spec/modules/ai.md 「설정」「비용」).

`SANDCORP_KIT["AI"]`:

    "ROUTES": {"summary.daily": ["anthropic:claude-…", "openai:gpt-…"]},  # 앞이 기본, 뒤는 대체
    "MAX_TOKENS": 1024,          # 프롬프트 판에 없을 때
    "STORE_INPUT": False,        # 입력 원문 저장(기본은 해시만)
    # 제공자 계정은 `ADAPTERS["ai.provider"]`(자리 `ai.provider` — `ai/slots.py`)

단가와 월 한도는 사용량 모듈(`kit_usage`)이 갖는다 — 단가표 `SANDCORP_KIT["USAGE"]["PRICES"]`,
월 한도는 규칙 `ai.monthly.cost`(`ai/usage.py` 가 선언, 값은 `USAGE["RULES"]`·테넌트별
`UsageLimit` 로 바꾼다). ai 는 호출 앞에 `usage.reserve`, 끝나면 `settle`(또는 `release`)을
부르는 쪽이다(`reserve`·`settle` 이 그 둘을 `AiRun` 에 잇는다).

`usage` 쪽 모델을 쓰는 모듈은 함수 안에서 import 한다 — 사용량 앱이 없어도 이 모듈은 읽힌다
(그때는 시작 점검 `kit_ai.E302`).
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal, cast

from django.db import transaction
from django.db.models import Q

from sandcorp_kit.ai.models import AiRun
from sandcorp_kit.ai.providers import JSON, LlmRequest, Usage
from sandcorp_kit.ai.signals import run_completed
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.errors import NeedsHuman
from sandcorp_kit.core.events import emit
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.core.transitions import ANY, DONE, FAILED, OPEN, Edge, StateMachine
from sandcorp_kit.usage import pricing
from sandcorp_kit.usage.errors import UsageLimitExceeded
from sandcorp_kit.usage.pricing import Price
from sandcorp_kit.usage.values import Amounts, Reservation
from sandcorp_kit.usage.values import Usage as UsageTokens
from sandcorp_kit.usage.windows import window_of

__all__ = [
    "AI_RUNS",
    "LIMIT_CODE_PREFIX",
    "AiNotConfigured",
    "CloseMode",
    "Price",
    "Target",
    "ai_settings",
    "cost",
    "estimate_input_tokens",
    "expire_run",
    "max_amounts",
    "max_cost",
    "month_of",
    "price",
    "reserve",
    "route",
    "settle",
]

# 한도 거부 행의 `error_code` — `usage_limit:<규칙 key>`.
LIMIT_CODE_PREFIX = "usage_limit:"
# 예약 TTL 은 usage 기본(15분) — 정산이 안 오면 `usage.expire` 가 예약액으로 확정한다.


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


def price(target: Target) -> Price:
    """`USAGE["PRICES"]` 의 단가 — 없으면 상한을 모르니 부르지 않는다."""
    found = pricing.price_by_name(target.key)
    if found is None:
        raise AiNotConfigured(f"모델 단가가 없다: {target.key} — USAGE['PRICES'] 에 넣는다")
    return found


def cost(target_price: Price, usage: Usage) -> Decimal:
    """usage 의 USD 비용(소수 6자리 올림) — 사용량 모듈이 버킷에 더하는 값과 같다."""
    return pricing.cost(target_price, UsageTokens(usage.input, usage.output, usage.cached))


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


def max_amounts(target_price: Price, request: LlmRequest) -> Amounts:
    """예약액 = 요청 1 · 토큰(입력 추정 + max_tokens) · 최대 비용(입력 추정 × 입력 단가 +
    `max_tokens` × 출력 단가)."""
    estimated = estimate_input_tokens(request)
    ceiling = cost(target_price, Usage(input=estimated, output=request.max_tokens))
    return Amounts(requests=1, tokens=estimated + request.max_tokens, cost_usd=ceiling)


def max_cost(target_price: Price, request: LlmRequest) -> Decimal:
    return max_amounts(target_price, request).cost_usd


def month_of(at: datetime) -> str:
    """`YYYY-MM` — `USAGE["TZ"]` 달력의 달(월 창 키와 같다)."""
    return window_of("month", at).key


_S = AiRun.Status
# 상태 전이표(M0.2 ②). 임대 없음 — 정산 조건은 `settled_at IS NULL` 뿐(상태 조건 없음).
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


def reserve(
    principal: Principal, run: AiRun, amounts: Amounts, *, subject: str | None = None
) -> Reservation | None:
    """호출 앞에 사용량 예약을 잡고 `run`(아직 저장 전)을 `pending` 으로 저장한다. 한도를 넘으면
    예약 없이 `budget_exceeded` 로 저장하고(`run.limit_error`·`error_code`) `None`.

    `usage.reserve` 는 자기 트랜잭션으로 커밋한다(호출이 나간 뒤 바깥이 롤백돼도 예약이 남게) —
    그래서 이 함수는 바깥 `atomic` 안에서 부를 수 없다(`TESTING` 제외). `AiRun` 저장이 실패하면
    잡은 예약을 돌려준다.
    """
    from sandcorp_kit.usage import service as usage

    try:
        reservation = usage.reserve(
            principal,
            call_type=f"ai.{run.purpose}",
            model=f"{run.provider}:{run.model}",
            amounts=amounts,
            subject=subject,
        )
    except UsageLimitExceeded as error:
        _refuse(run, error)
        return None
    run.usage_reservation_id = reservation.id
    try:
        AI_RUNS.check_initial(_S.PENDING, run)
        run.save(force_insert=True)
    except BaseException:
        usage.release(reservation)
        raise
    return reservation


def _refuse(run: AiRun, error: UsageLimitExceeded) -> None:
    rule = str(error.extra.get("rule", ""))
    run.error_code = f"{LIMIT_CODE_PREFIX}{rule}"[:120]
    run.error = str(error)
    run.limit_error = error
    run.settled_at = now()
    with transaction.atomic():
        AI_RUNS.check_initial(_S.BUDGET_EXCEEDED, run)
        run.save(force_insert=True)
        _completed(run)


CloseMode = Literal["actual", "reserved", "release"]


def settle(
    run: AiRun,
    amount: Decimal,
    status: str,
    *,
    reservation: Reservation | None = None,
    close: CloseMode = "actual",
    usage: Usage | None = None,
    output: JSON = None,
    latency_ms: int = 0,
    error: str = "",
    error_code: str = "",
) -> bool:
    """예약을 닫고 `AiRun` 을 끝 상태로 옮긴다. 이미 정산됐으면 아무것도 안 하고 거짓.

    `close`: `actual` = 실제 `usage` 로 정산, `reserved` = 응답을 잃어(effect=possible) 예약액으로
    확정, `release` = 요청이 나가지 않아(effect=none) 전액 돌려준다. **예약 행을 먼저** 닫고 `AiRun`
    을 나중에 잠근다 — 만료 신호 구독자(`expired`)와 같은 순서라 교착이 없다. `amount` 는 `AiRun`
    에 남기는 비용(USD)이다.
    """
    from sandcorp_kit.usage import service as usage_service

    edge = f"settle_{status}"  # 없는 도착 상태면 KitConfigError(간선 없음)
    with transaction.atomic():
        if reservation is not None:
            if close == "release":
                usage_service.release(reservation)
            else:
                tokens = usage or Usage()
                usage_service.settle(
                    reservation,
                    UsageTokens(tokens.input, tokens.output, tokens.cached),
                    charge_reserved=close == "reserved",
                )
        values: dict[str, Any] = {  # Any: transition(**fields) 의 guard 키워드와 겹치지 않게
            "cost_usd": amount,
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
        run.refresh_from_db()
        _completed(run)
    return True


def expire_run(
    *, tenant_id: str, reservation: int, amounts: Mapping[str, object], **kwargs: object
) -> None:
    """`usage.reservation.expired` 구독 — 시한이 지나 예약액으로 확정된 예약의 `AiRun`(열린
    `pending`)을 `error` 로 닫는다. 만료 트랜잭션 안(예약 행을 먼저 닫은 뒤)에서 불리므로
    `AiRun` 을 나중에 잠그는 순서가 지켜진다."""
    ceiling = Decimal(str(amounts.get("cost_usd", 0)))
    for run in AiRun.objects.filter(usage_reservation_id=reservation, settled_at__isnull=True):
        settle(run, ceiling, AiRun.Status.ERROR, error="unsettled: 예약 시한 초과")
