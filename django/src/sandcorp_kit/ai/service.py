"""AI 실행(spec/modules/ai.md 「흐름」). 코드는 용도 이름만 부른다.

    run = ai.run(principal, "summary.daily", variables={...}, input_ref="dashboard:2026-12-01")

용도 경로의 앞 모델부터 차례로: 사용량 예약(`usage.reserve`) → 호출 → 정산(`settle`·`release`).
제공자 오류면 다음(대체) 모델로 넘어가 새로 예약한다(모델마다 한 번). 한도에 걸리면 호출하지 않고
`budget_exceeded` 로 멈춘다. `raise_for(run)` 은 끝 상태를 HTTP 오류로 바꾼다.

예약은 자기 트랜잭션으로 커밋해야 하므로 `run` 은 바깥 `transaction.atomic` 안에서 부르지 않는다.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from decimal import Decimal

from sandcorp_kit.ai import budget, prompts
from sandcorp_kit.ai.llm import (
    EFFORTS,
    JSON,
    THINKING_MODES,
    THINKING_RESERVE,
    LlmRequest,
    Message,
    ProviderError,
    output_ceiling,
)
from sandcorp_kit.ai.models import AiRun
from sandcorp_kit.ai.slots import llm_provider
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.errors import Rejected, Transient
from sandcorp_kit.core.fields import pii_policy
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.usage.errors import UsageLimitExceeded

PROVIDER_UNCERTAIN = "provider_uncertain"
OUTPUT_TRUNCATED = "output_truncated"  # 답이 출력 한도(max_tokens)에서 잘림


class AiBudgetExceeded(UsageLimitExceeded):
    """월 한도(규칙 `ai.monthly.cost` 등 `ai.*` 호출에 걸린 한도)를 넘어 호출하지 않았다.

    `UsageLimitExceeded` 의 하위 — 같은 429·`Retry-After`(창 끝까지)이고 `extra` 는 `rule`·
    `window`·`ai_run`(`AiRun` id)이다. 코드만 `ai_budget_exceeded` 로 따로 둔다.
    """

    code = "ai_budget_exceeded"
    status = 429


class AiUnavailable(Transient):
    code = "ai_unavailable"
    status = 503


class AiRefused(Rejected):
    code = "ai_refused"
    status = 422


def subject_of(principal: Principal) -> str:
    """사용량 주체(`kind:id` — `scope=subject` 규칙이 읽는다)."""
    return f"{principal.kind}:{principal.sub}"


def _who(principal: Principal) -> str:
    return principal.user_id or f"{principal.iss} {principal.sub}"


def _choice(name: str, value: object, allowed: tuple[str, ...]) -> str | None:
    if value is None or value == "":
        return None
    if value not in allowed:
        raise ValueError(f"{name} 는 {'·'.join(allowed)} 중 하나여야 한다: {value!r}")
    return str(value)


def truncated(record: AiRun) -> bool:
    """답이 출력 한도(`max_tokens`)에서 잘렸는가 — 「JSON 못 읽음」과 구분하는 길."""
    output = record.output if isinstance(record.output, dict) else {}
    return record.error_code == OUTPUT_TRUNCATED or output.get("truncated") is True


def _int(value: JSON, fallback: int) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else fallback


def run(
    principal: Principal,
    purpose: str,
    *,
    variables: Mapping[str, object],
    input_ref: str = "",
    prompt_key: str | None = None,
    thinking: str | None = None,
    effort: str | None = None,
) -> AiRun:
    """호출하고 끝난 `AiRun`(ok·refused·error·budget_exceeded)을 돌려준다.

    프롬프트 키는 기본이 용도 이름이다. `thinking`(`adaptive`·`off`)·`effort`(`low`~`max`)는
    anthropic 이 읽는다 — 안 주면 프롬프트 판 `params` 의 같은 이름, 그것도 없으면 `adaptive`·모델
    기본. `max_tokens` 는 답 길이이고, 생각을 켠 호출은 요청에 `AI.THINKING_RESERVE`(기본 2048)가
    더해져 나간다(`llm.output_ceiling`). 답이 출력 한도에서 잘리면 `AiRun.error_code ==
    "output_truncated"`(JSON 을 기대한 호출) 또는 `output["truncated"]`(글) — `truncated(run)`.
    """
    version = prompts.active(prompt_key or purpose)
    policy = pii_policy()  # privacy 앱이 있으면 개인정보를 마스킹한 사본만 모델·기록에 나간다
    scrubbed = policy.scrub_input(variables) if policy is not None else variables
    text = prompts.render(
        version.template, scrubbed if isinstance(scrubbed, Mapping) else variables
    )
    params = version.params if isinstance(version.params, dict) else {}
    default_max = _int(budget.ai_settings().get("MAX_TOKENS", 1024), 1024)  # type: ignore[arg-type]
    max_tokens = _int(params.get("max_tokens"), default_max)
    temperature = params.get("temperature")
    think = _choice("thinking", thinking or params.get("thinking"), THINKING_MODES)
    depth = _choice("effort", effort or params.get("effort"), EFFORTS)
    reserve = _int(budget.ai_settings().get("THINKING_RESERVE", THINKING_RESERVE), THINKING_RESERVE)  # type: ignore[arg-type]
    schema = version.output_schema if isinstance(version.output_schema, dict) else None
    digest = hashlib.sha256(f"{version.system}\n\n{text}".encode()).hexdigest()
    store = bool(budget.ai_settings().get("STORE_INPUT", False))
    previous: AiRun | None = None
    # 계정·정책(공통 해석 경계 ①–⑥)은 예약·기록 전에, 대체 모델 것까지 모두 — 설정 오류는
    # 행·예약액을 남기지 않는다(앞 모델이 먼저 불려 `AiRun` 이 남은 채 대체 경로에서 터지지 않는다)
    chain = [(target, llm_provider.resolve(target.provider)) for target in budget.route(purpose)]
    for target, model in chain:
        request = LlmRequest(
            model=target.model,
            system=version.system,
            messages=[Message("user", text)],
            max_tokens=(
                output_ceiling(max_tokens, think, reserve)
                if target.provider == "anthropic"
                else max_tokens
            ),
            temperature=float(temperature) if isinstance(temperature, int | float) else None,
            response_schema=schema,
            thinking=think,
            effort=depth,
        )
        unit = budget.price(target)
        amounts = budget.max_amounts(unit, request)
        ceiling = amounts.cost_usd
        record = AiRun(
            purpose=purpose,
            prompt_version=version,
            provider=target.provider,
            model=target.model,
            input_ref=input_ref,
            input_digest=digest,
            input_text=text if store else "",
            month=budget.month_of(now()),
            principal=_who(principal),
            principal_kind=principal.kind,
            fallback_from=previous,
        )
        reservation = budget.reserve(principal, record, amounts, subject=subject_of(principal))
        if reservation is None:  # 한도 거부 — 호출 0
            return record
        try:
            answer = model.complete(request)
        except ProviderError as error:
            # 응답이 왔으면 과금된 usage 만큼, 보낸 뒤 응답을 잃었으면(effect=possible) 최대 비용
            # (예약액)으로 확정, 요청이 나가지 않았으면(effect=none) 예약을 전액 돌려준다.
            close: budget.CloseMode
            if error.uncertain:
                close, charged = "reserved", ceiling
            elif error.answered:
                close, charged = "actual", budget.cost(unit, error.usage)
            else:
                close, charged = "release", Decimal(0)
            budget.settle(
                record,
                charged,
                AiRun.Status.ERROR,
                reservation=reservation,
                close=close,
                usage=error.usage,
                error=str(error),
                error_code=(
                    PROVIDER_UNCERTAIN
                    if error.uncertain
                    else OUTPUT_TRUNCATED
                    if error.truncated
                    else ""
                ),
            )
            record.refresh_from_db()
            if error.uncertain:  # 보낸 뒤 응답을 잃음 — 과금됐을 수 있어 대체하지 않는다(C10)
                return record
            previous = record
            continue
        status = AiRun.Status.REFUSED if answer.refused else AiRun.Status.OK
        output: dict[str, JSON] = {"text": answer.text, "model": answer.model}
        if answer.stop_reason:
            output["stop_reason"] = answer.stop_reason
        if answer.truncated:
            output["truncated"] = True
        if answer.json is not None:
            output["json"] = answer.json
        if answer.tool_calls:
            output["tool_calls"] = [
                {"id": c.id, "name": c.name, "input": c.input} for c in answer.tool_calls
            ]
        budget.settle(
            record,
            budget.cost(unit, answer.usage),
            status,
            reservation=reservation,
            usage=answer.usage,
            output=output,
            latency_ms=answer.latency_ms,
        )
        record.refresh_from_db()
        return record
    assert previous is not None  # route() 는 비지 않는다
    return previous


def _exceeded(record: AiRun) -> AiBudgetExceeded:
    """거부 행 → `AiBudgetExceeded`. 방금 거부된 행은 사용량이 낸 오류(규칙·창·`Retry-After`)를
    그대로 쓰고, 저장된 행을 나중에 읽었으면 `error_code` 의 규칙 key 로 창 끝을 다시 구한다."""
    limit = record.limit_error
    if limit is not None:
        rule = str(limit.extra.get("rule", ""))
        window = str(limit.extra.get("window", ""))
        retry = limit.retry_after
    else:
        rule = record.error_code.removeprefix(budget.LIMIT_CODE_PREFIX)
        window, retry = _window_of_rule(rule)
    return AiBudgetExceeded(
        "AI 사용 한도를 넘는다",
        rule=rule,
        window=window,
        retry_after=retry,
        extra={"ai_run": record.pk},
    )


def _window_of_rule(rule_key: str) -> tuple[str, int | None]:
    from sandcorp_kit.usage import rules
    from sandcorp_kit.usage.windows import retry_after, window_of

    for rule in rules.load()[0]:
        if rule.key == rule_key:
            moment = now()
            window = window_of(rule.window, moment)
            return window.name, retry_after(window, moment)
    return "", None


def raise_for(record: AiRun) -> AiRun:
    """ok 가 아니면 오류.

    한도 429 `ai_budget_exceeded`, 거절 422 `ai_refused`, 오류 503 `ai_unavailable`.
    """
    if record.status == AiRun.Status.BUDGET_EXCEEDED:
        raise _exceeded(record)
    if record.status == AiRun.Status.REFUSED:
        raise AiRefused("모델이 답을 거절했다", extra={"run": record.pk})
    if record.status != AiRun.Status.OK:
        if truncated(record):
            raise AiUnavailable(
                "답이 출력 한도에서 잘렸다", extra={"run": record.pk, "reason": "truncated"}
            )
        raise AiUnavailable("AI 제공자가 답하지 않았다", extra={"run": record.pk})
    return record
