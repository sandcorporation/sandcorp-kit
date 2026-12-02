"""AI 실행(spec/modules/ai.md 「흐름」). 코드는 용도 이름만 부른다.

    run = ai.run(principal, "summary.daily", variables={...}, input_ref="dashboard:2026-12-01")

용도 경로의 앞 모델부터 차례로: 예약 → 호출 → 정산. 제공자 오류면 다음(대체) 모델로 넘어가 새로
예약한다(모델마다 한 번). 한도에 걸리면 호출하지 않고 `budget_exceeded` 로 멈춘다.
`raise_for(run)` 은 끝 상태를 HTTP 오류로 바꾼다.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping

from sandcorp_kit.ai import budget, prompts
from sandcorp_kit.ai.llm import JSON, LlmRequest, Message, ProviderError
from sandcorp_kit.ai.models import AiRun
from sandcorp_kit.ai.slots import llm_provider
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.errors import Rejected, Transient
from sandcorp_kit.core.fields import pii_policy
from sandcorp_kit.core.principal import Principal

PROVIDER_UNCERTAIN = "provider_uncertain"


class AiBudgetExceeded(Rejected):
    code = "ai_budget_exceeded"
    status = 429


class AiUnavailable(Transient):
    code = "ai_unavailable"
    status = 503


class AiRefused(Rejected):
    code = "ai_refused"
    status = 422


def _who(principal: Principal) -> str:
    return principal.user_id or f"{principal.iss} {principal.sub}"


def _int(value: JSON, fallback: int) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else fallback


def run(
    principal: Principal,
    purpose: str,
    *,
    variables: Mapping[str, object],
    input_ref: str = "",
    prompt_key: str | None = None,
) -> AiRun:
    """호출하고 끝난 `AiRun`(ok·refused·error·budget_exceeded)을 돌려준다.

    프롬프트 키는 기본이 용도 이름이다.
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
    schema = version.output_schema if isinstance(version.output_schema, dict) else None
    digest = hashlib.sha256(f"{version.system}\n\n{text}".encode()).hexdigest()
    store = bool(budget.ai_settings().get("STORE_INPUT", False))
    fx = budget.krw_per_usd()
    previous: AiRun | None = None
    # 계정·정책(공통 해석 경계 ①–⑥)은 예약·기록 전에, 대체 모델 것까지 모두 — 설정 오류는
    # 행·예약액을 남기지 않는다(앞 모델이 먼저 불려 `AiRun` 이 남은 채 대체 경로에서 터지지 않는다)
    chain = [(target, llm_provider.resolve(target.provider)) for target in budget.route(purpose)]
    for target, model in chain:
        request = LlmRequest(
            model=target.model,
            system=version.system,
            messages=[Message("user", text)],
            max_tokens=max_tokens,
            temperature=float(temperature) if isinstance(temperature, int | float) else None,
            response_schema=schema,
        )
        unit = budget.price(target)
        ceiling = budget.max_cost(unit, request, fx)
        record = budget.reserve(
            AiRun(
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
            ),
            ceiling,
        )
        if record.status == AiRun.Status.BUDGET_EXCEEDED:
            return record
        try:
            answer = model.complete(request)
        except ProviderError as error:
            # 응답이 왔으면 과금된 usage 만큼, 응답 없이 끊겼으면 최대 비용(예약액)으로.
            charged = budget.cost(unit, error.usage, fx) if error.answered else ceiling
            budget.settle(
                record,
                charged,
                AiRun.Status.ERROR,
                usage=error.usage,
                error=str(error),
                error_code=PROVIDER_UNCERTAIN if error.uncertain else "",
            )
            record.refresh_from_db()
            if error.uncertain:  # 보낸 뒤 응답을 잃음 — 과금됐을 수 있어 대체하지 않는다(C10)
                return record
            previous = record
            continue
        status = AiRun.Status.REFUSED if answer.refused else AiRun.Status.OK
        output: dict[str, JSON] = {"text": answer.text, "model": answer.model}
        if answer.json is not None:
            output["json"] = answer.json
        if answer.tool_calls:
            output["tool_calls"] = [
                {"id": c.id, "name": c.name, "input": c.input} for c in answer.tool_calls
            ]
        budget.settle(
            record,
            budget.cost(unit, answer.usage, fx),
            status,
            usage=answer.usage,
            output=output,
            latency_ms=answer.latency_ms,
        )
        record.refresh_from_db()
        return record
    assert previous is not None  # route() 는 비지 않는다
    return previous


def raise_for(record: AiRun) -> AiRun:
    """ok 가 아니면 오류.

    한도 429 `ai_budget_exceeded`, 거절 422 `ai_refused`, 오류 503 `ai_unavailable`.
    """
    if record.status == AiRun.Status.BUDGET_EXCEEDED:
        raise AiBudgetExceeded("이번 달 AI 한도를 넘는다", extra={"run": record.pk})
    if record.status == AiRun.Status.REFUSED:
        raise AiRefused("모델이 답을 거절했다", extra={"run": record.pk})
    if record.status != AiRun.Status.OK:
        raise AiUnavailable("AI 제공자가 답하지 않았다", extra={"run": record.pk})
    return record
