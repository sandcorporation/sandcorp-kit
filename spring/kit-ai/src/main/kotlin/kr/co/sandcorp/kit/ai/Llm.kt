package kr.co.sandcorp.kit.ai

/** LLM 제공자 형식(spec/modules/ai.md 「LlmProvider」) — 어댑터 없이 형식만. */
data class Message(val role: String, val content: String)

data class ToolSpec(val name: String, val description: String, val inputSchema: Map<String, Any?>)

data class LlmRequest(
    val model: String,
    val system: String,
    val messages: List<Message>,
    val maxTokens: Int,
    val temperature: Double? = null,
    val tools: List<ToolSpec> = emptyList(),
    /** JSON 출력 — 어댑터는 스키마를 시스템 지시에 덧붙이고 답을 JSON 으로 읽는다. */
    val responseSchema: Map<String, Any?>? = null,
)

/** 토큰 수. `input` 은 캐시에서 읽지 않은 입력, `cached` 는 캐시에서 읽은 입력. */
data class Usage(val input: Long = 0, val output: Long = 0, val cached: Long = 0) {
    fun asJson(): Map<String, Any?> = linkedMapOf("in" to input, "out" to output, "cached" to cached)
}

data class ToolCall(val id: String, val name: String, val input: Map<String, Any?>)

data class LlmResponse(
    val text: String,
    val usage: Usage,
    val model: String,
    val latencyMs: Int = 0,
    val json: Any? = null,
    val toolCalls: List<ToolCall> = emptyList(),
    val refused: Boolean = false,
)

/**
 * 제공자 호출 실패. [answered] 는 응답(HTTP 상태)이 왔는가, [uncertain] 은 요청 바이트를 쓴 뒤 응답을 잃었는가
 * (관문 `effect=possible` — 과금됐을 수 있어 대체 모델로 넘어가지 않는다).
 */
class ProviderError(
    message: String,
    val answered: Boolean,
    val status: Int = 0,
    val usage: Usage? = null,
    val uncertain: Boolean = false,
) : RuntimeException(message)

/** 자리 `ai.provider` 의 인터페이스. */
interface LlmProvider {
    fun complete(request: LlmRequest): LlmResponse
}
