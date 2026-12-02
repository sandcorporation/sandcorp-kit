package kr.co.sandcorp.kit.ai

import kr.co.sandcorp.kit.core.errors.KitConfigError
import kr.co.sandcorp.kit.core.ext.KitSlotResolver
import kr.co.sandcorp.kit.core.tenancy.Principal
import java.security.MessageDigest

const val PROVIDER_UNCERTAIN = "provider_uncertain"

/** 개인정보 가림(privacy 모듈이 있을 때) — Spring 판에는 모듈이 없어 기본은 그대로다. */
fun interface InputScrubber {
    fun scrub(variables: Map<String, Any?>): Map<String, Any?>
}

/**
 * AI 실행(spec/modules/ai.md 「흐름」). 코드는 용도 이름만 부른다.
 * 용도 경로의 앞 모델부터 차례로: 예약 → 호출 → 정산. 제공자 오류면 다음(대체) 모델로 넘어가 새로 예약한다(모델마다 한 번).
 * 한도에 걸리면 호출하지 않고 `budget_exceeded` 로 멈춘다.
 */
class AiService(
    private val ledger: AiLedger,
    private val prompts: Prompts,
    private val resolver: KitSlotResolver,
    private val settings: () -> AiSettings,
    private val scrubber: InputScrubber = InputScrubber { it },
) {
    private fun who(principal: Principal): String = principal.userId ?: "${principal.iss} ${principal.sub}"

    private fun sha256(text: String): String = MessageDigest.getInstance("SHA-256").digest(text.toByteArray()).joinToString("") { "%02x".format(it) }

    /** 호출하고 끝난 [AiRun](ok·refused·error·budget_exceeded)을 돌려준다. 프롬프트 키는 기본이 용도 이름이다. */
    fun run(principal: Principal, purpose: String, variables: Map<String, Any?>, inputRef: String = "", promptKey: String? = null): AiRun {
        val config = settings()
        val version = prompts.active(promptKey ?: purpose)
        val text = renderPrompt(version.template, scrubber.scrub(variables))
        val maxTokens = (version.params["max_tokens"] as? Number)?.toInt() ?: config.maxTokens
        val temperature = (version.params["temperature"] as? Number)?.toDouble()
        val digest = sha256("${version.system}\n\n$text")
        var previous: AiRun? = null
        // 계정·정책(공통 해석 경계)은 예약·기록 전에, 대체 모델 것까지 모두 — 설정 오류는 행·예약액을 남기지 않는다.
        val chain = config.route(purpose).map { it to resolver.resolve(AiSlots.PROVIDER, it.provider) }
        for ((target, model) in chain) {
            val request = LlmRequest(target.model, version.system, listOf(Message("user", text)), maxTokens, temperature, responseSchema = version.outputSchema)
            val unit = config.price(target)
            val ceiling = maxCostKrw(unit, request, config.krwPerUsd)
            val record = ledger.reserve(
                AiRun(
                    purpose = purpose,
                    promptVersion = version,
                    provider = target.provider,
                    model = target.model,
                    inputRef = inputRef,
                    inputDigest = digest,
                    inputText = if (config.storeInput) text else "",
                    month = config.monthOf(kr.co.sandcorp.kit.core.clock.KitClock.now()),
                    principal = who(principal),
                    principalKind = principal.kind.wire,
                    fallbackFrom = previous,
                ),
                ceiling,
            )
            if (record.status == AiStatus.BUDGET_EXCEEDED) return record
            val answer = try {
                model.complete(request)
            } catch (error: ProviderError) {
                // 응답이 왔으면 과금된 usage 만큼, 응답 없이 끊겼으면 최대 비용(예약액)으로.
                val charged = if (error.answered) costKrw(unit, error.usage ?: Usage(), config.krwPerUsd) else ceiling
                ledger.settle(record, charged, AiStatus.ERROR, usage = error.usage, error = error.message.orEmpty(), errorCode = if (error.uncertain) PROVIDER_UNCERTAIN else "")
                val settled = ledger.reload(record)
                if (error.uncertain) return settled // 보낸 뒤 응답을 잃음 — 과금됐을 수 있어 대체하지 않는다(C10)
                previous = settled
                continue
            } catch (error: KitConfigError) {
                throw error
            }
            val status = if (answer.refused) AiStatus.REFUSED else AiStatus.OK
            val output = linkedMapOf<String, Any?>("text" to answer.text, "model" to answer.model)
            if (answer.json != null) output["json"] = answer.json
            if (answer.toolCalls.isNotEmpty()) output["tool_calls"] = answer.toolCalls.map { mapOf("id" to it.id, "name" to it.name, "input" to it.input) }
            ledger.settle(record, costKrw(unit, answer.usage, config.krwPerUsd), status, usage = answer.usage, output = output, latencyMs = answer.latencyMs)
            return ledger.reload(record)
        }
        return checkNotNull(previous) { "route() 는 비지 않는다" }
    }

    /** ok 가 아니면 오류 — 한도 429 `ai_budget_exceeded`, 거절 422 `ai_refused`, 오류 503 `ai_unavailable`. */
    fun raiseFor(record: AiRun): AiRun = when (record.status) {
        AiStatus.OK -> record
        AiStatus.BUDGET_EXCEEDED -> throw AiBudgetExceeded("이번 달 AI 한도를 넘는다", mapOf("run" to record.id))
        AiStatus.REFUSED -> throw AiRefused("모델이 답을 거절했다", mapOf("run" to record.id))
        else -> throw AiUnavailable("AI 제공자가 답하지 않았다", mapOf("run" to record.id))
    }
}
