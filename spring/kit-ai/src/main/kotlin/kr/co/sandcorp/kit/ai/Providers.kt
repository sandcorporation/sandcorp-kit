package kr.co.sandcorp.kit.ai

import kr.co.sandcorp.kit.core.effects.guardEffect
import kr.co.sandcorp.kit.core.ext.AccountRef
import kr.co.sandcorp.kit.core.ext.AdapterSpec
import kr.co.sandcorp.kit.core.ext.Cardinality
import kr.co.sandcorp.kit.core.ext.Health
import kr.co.sandcorp.kit.core.ext.HealthStatus
import kr.co.sandcorp.kit.core.ext.KitAdapter
import kr.co.sandcorp.kit.core.ext.KitSlot
import kr.co.sandcorp.kit.core.ext.SAME_NAME
import kr.co.sandcorp.kit.core.ext.statusHealth
import kr.co.sandcorp.kit.core.outbound.Effect
import kr.co.sandcorp.kit.core.outbound.Header
import kr.co.sandcorp.kit.core.outbound.Limits
import kr.co.sandcorp.kit.core.outbound.Network
import kr.co.sandcorp.kit.core.outbound.OutboundFailed
import kr.co.sandcorp.kit.core.outbound.OutboundRefused
import kr.co.sandcorp.kit.core.outbound.Payload
import kr.co.sandcorp.kit.core.outbound.Target
import kr.co.sandcorp.kit.core.outbound.Transmitter
import kr.co.sandcorp.kit.core.outbound.configuredTransmitter
import kr.co.sandcorp.kit.core.outbound.parseOutboundUrl
import tools.jackson.databind.json.JsonMapper

/**
 * 어댑터가 쓰는 바깥 자원 — 어댑터 생성자는 `(options, account)` 로 고정이라 전송 자원은 여기서 얻는다.
 * 자동 설정이 채우고, 시험은 [kr.co.sandcorp.kit.core.outbound.testing.FakeNetwork] 를 건다.
 */
object AiRuntime {
    @Volatile
    var network: Network = Network()

    /** `OUTBOUND.ALLOW` — 배포가 허용한 정확한 출처들. */
    @Volatile
    var allow: () -> Set<String> = { emptySet() }

    /** 용도 경로가 부르는 제공자 이름 — 점검·기동·health 가 이 키들의 바인딩도 본다. */
    @Volatile
    var routeProviders: () -> Collection<String> = { emptyList() }
}

internal val AI_MAPPER: JsonMapper = JsonMapper.builder().build()

/** `ai.provider` — 열린 keyed 자리(키는 제공자 이름, 경로 `이름:모델` 의 앞). */
object AiSlots {
    const val NAME = "ai.provider"

    val PROVIDER: KitSlot<LlmProvider> by lazy {
        KitSlot(
            NAME,
            LlmProvider::class.java,
            fake = "fake",
            adapters = mapOf(
                "anthropic" to AnthropicProvider::class.java.name,
                "openai" to OpenAIProvider::class.java.name,
                "fake" to FakeProvider::class.java.name,
            ),
            cardinality = Cardinality.KEYED,
            defaultAll = SAME_NAME,
            usedKeys = { AiRuntime.routeProviders() },
        )
    }
}

private fun toLong(value: Any?): Long = (value as? Number)?.toLong() ?: 0L

private fun schemaInstruction(schema: Map<String, Any?>?): String =
    if (schema == null) "" else "\n\n다음 JSON 스키마에 맞는 JSON 객체 하나만 답한다. 설명·코드 울타리 없이.\n" + AI_MAPPER.writeValueAsString(schema)

/** JSON 출력 읽기. 코드 울타리(```)를 걷어 낸다. 못 읽으면 응답은 온 [ProviderError]. */
fun parseJsonOutput(text: String): Any? {
    var body = text.trim()
    if (body.startsWith("```")) {
        body = if ('\n' in body) body.substringAfter('\n') else ""
        body = body.substringBeforeLast("```")
    }
    return try {
        AI_MAPPER.readValue(body, Any::class.java)
    } catch (e: RuntimeException) {
        throw ProviderError("JSON 출력을 읽지 못했다", answered = true)
    }
}

private fun finish(request: LlmRequest, text: String, usage: Usage, model: String, latency: Int, calls: List<ToolCall>, refused: Boolean): LlmResponse {
    var parsed: Any? = null
    if (request.responseSchema != null && !refused && calls.isEmpty()) {
        parsed = try {
            parseJsonOutput(text)
        } catch (e: ProviderError) {
            throw ProviderError(e.message.orEmpty(), answered = true, usage = usage)
        }
    }
    return LlmResponse(text, usage, model, latency, parsed, calls, refused)
}

/** 계정 옵션 `API_KEY`·`BASE_URL` → 관문 `configured` 전송기(`LLM` 한도, 키는 끝점에만). health 는 모델 목록 GET 하나. */
abstract class HttpProvider(options: Map<String, Any?>, account: AccountRef) : KitAdapter(options, account), LlmProvider {
    protected abstract val defaultBase: String
    protected abstract val path: String
    protected abstract val label: String

    /** 시험이 가짜 네트워크 전송기를 건다. 없으면 계정 옵션으로 만든다. */
    var transport: Transmitter? = null
    var healthTransport: Transmitter? = null

    protected abstract fun credential(key: String, target: Target): Header

    protected open fun healthHeaders(): Map<String, String> = emptyMap()

    private val base: String get() = option("BASE_URL").ifEmpty { defaultBase }.trimEnd('/')

    fun transmitter(network: Network = AiRuntime.network): Transmitter {
        val url = parseOutboundUrl(base + path)
        return configuredTransmitter("ai.provider/$label", listOf(url.origin), Limits.LLM, listOf(credential(option("API_KEY"), Target(url.origin, "POST", url.path))), emptyList(), network, AiRuntime.allow)
    }

    private fun healthTransmitter(): Transmitter {
        val url = parseOutboundUrl("$base/v1/models")
        return configuredTransmitter("ai.provider/$label/health", listOf(url.origin), Limits.HEALTH, listOf(credential(option("API_KEY"), Target(url.origin, "GET", url.path))), emptyList(), AiRuntime.network, AiRuntime.allow)
    }

    override fun health(): Health = try {
        statusHealth((healthTransport ?: healthTransmitter()).fetch("$base/v1/models", "GET", healthHeaders()).status)
    } catch (e: OutboundRefused) {
        Health(HealthStatus.DOWN, "관문 거부: ${e.reason.wire}")
    } catch (e: OutboundFailed) {
        Health(HealthStatus.DOWN, "${e.stage.wire}/${e.reason}")
    }

    /** 관문으로 POST 하나. 요청 전 실패·거부 → 응답 없는 오류, 요청 바이트를 쓴 뒤 응답을 잃음 → 불확실. */
    protected fun post(headers: Map<String, String>, payload: Map<String, Any?>): Pair<Map<String, Any?>, Int> {
        val sender = transport ?: transmitter().also { transport = it }
        val started = System.nanoTime()
        val reply = try {
            sender.fetch("$base$path", "POST", headers, Payload.Json(payload))
        } catch (e: OutboundRefused) {
            throw ProviderError("관문 거부: ${e.reason.wire}", answered = false)
        } catch (e: OutboundFailed) {
            throw ProviderError("연결 실패: ${e.stage.wire}/${e.reason}", answered = false, uncertain = e.effect == Effect.POSSIBLE)
        }
        val latency = ((System.nanoTime() - started) / 1_000_000).toInt()
        val data = try {
            @Suppress("UNCHECKED_CAST")
            AI_MAPPER.readValue(reply.text().ifEmpty { "{}" }, Any::class.java) as? Map<String, Any?>
        } catch (e: RuntimeException) {
            throw ProviderError("응답 본문이 JSON 이 아니다(HTTP ${reply.status})", answered = true, status = reply.status)
        } ?: throw ProviderError("응답 본문 모양이 틀렸다", answered = true, status = reply.status)
        if (reply.status >= 400) {
            val detail = (data["error"] as? Map<*, *>)?.get("message")?.toString().orEmpty()
            throw ProviderError("HTTP ${reply.status}: $detail", answered = true, status = reply.status)
        }
        return data to latency
    }

    protected fun finishWith(request: LlmRequest, text: String, usage: Usage, model: String, latency: Int, calls: List<ToolCall>, refused: Boolean) =
        finish(request, text, usage, model, latency, calls, refused)
}

@AdapterSpec(fake = false, requiredOptions = ["API_KEY"], name = "anthropic")
class AnthropicProvider(options: Map<String, Any?>, account: AccountRef) : HttpProvider(options, account) {
    override val defaultBase = "https://api.anthropic.com"
    override val path = "/v1/messages"
    override val label = "anthropic"

    override fun credential(key: String, target: Target) = Header("x-api-key", key, listOf(target))

    override fun healthHeaders() = mapOf("anthropic-version" to VERSION)

    override fun complete(request: LlmRequest): LlmResponse {
        guardEffect("제공자 complete")
        val payload = linkedMapOf<String, Any?>(
            "model" to request.model,
            "max_tokens" to request.maxTokens,
            "system" to request.system + schemaInstruction(request.responseSchema),
            "messages" to request.messages.map { mapOf("role" to it.role, "content" to it.content) },
        )
        request.temperature?.let { payload["temperature"] = it }
        if (request.tools.isNotEmpty()) payload["tools"] = request.tools.map { mapOf("name" to it.name, "description" to it.description, "input_schema" to it.inputSchema) }
        val (data, latency) = post(mapOf("anthropic-version" to VERSION, "content-type" to "application/json"), payload)
        val raw = data["usage"] as? Map<*, *> ?: emptyMap<String, Any?>()
        val usage = Usage(toLong(raw["input_tokens"]), toLong(raw["output_tokens"]), toLong(raw["cache_read_input_tokens"]))
        val texts = StringBuilder()
        val calls = mutableListOf<ToolCall>()
        for (block in (data["content"] as? List<*>).orEmpty()) {
            if (block !is Map<*, *>) continue
            when (block["type"]) {
                "text" -> texts.append(block["text"]?.toString().orEmpty())
                "tool_use" -> {
                    @Suppress("UNCHECKED_CAST")
                    calls += ToolCall(block["id"]?.toString().orEmpty(), block["name"]?.toString().orEmpty(), (block["input"] as? Map<String, Any?>).orEmpty())
                }
            }
        }
        return finishWith(request, texts.toString(), usage, data["model"]?.toString() ?: request.model, latency, calls, data["stop_reason"] == "refusal")
    }

    companion object {
        const val VERSION = "2023-06-01"
    }
}

@AdapterSpec(fake = false, requiredOptions = ["API_KEY"], name = "openai")
class OpenAIProvider(options: Map<String, Any?>, account: AccountRef) : HttpProvider(options, account) {
    override val defaultBase = "https://api.openai.com"
    override val path = "/v1/chat/completions"
    override val label = "openai"

    override fun credential(key: String, target: Target) = Header("Authorization", "Bearer $key", listOf(target))

    override fun complete(request: LlmRequest): LlmResponse {
        guardEffect("제공자 complete")
        val messages = mutableListOf<Any?>(mapOf("role" to "system", "content" to request.system + schemaInstruction(request.responseSchema)))
        request.messages.forEach { messages += mapOf("role" to it.role, "content" to it.content) }
        val payload = linkedMapOf<String, Any?>("model" to request.model, "messages" to messages, "max_completion_tokens" to request.maxTokens)
        request.temperature?.let { payload["temperature"] = it }
        if (request.tools.isNotEmpty()) {
            payload["tools"] = request.tools.map { mapOf("type" to "function", "function" to mapOf("name" to it.name, "description" to it.description, "parameters" to it.inputSchema)) }
        }
        val (data, latency) = post(mapOf("Content-Type" to "application/json"), payload)
        val raw = data["usage"] as? Map<*, *> ?: emptyMap<String, Any?>()
        val cached = toLong((raw["prompt_tokens_details"] as? Map<*, *>)?.get("cached_tokens"))
        val usage = Usage(maxOf(toLong(raw["prompt_tokens"]) - cached, 0), toLong(raw["completion_tokens"]), cached)
        val first = (data["choices"] as? List<*>)?.firstOrNull() as? Map<*, *>
        val message = first?.get("message") as? Map<*, *> ?: emptyMap<String, Any?>()
        val calls = mutableListOf<ToolCall>()
        for (call in (message["tool_calls"] as? List<*>).orEmpty()) {
            val function = (call as? Map<*, *>)?.get("function") as? Map<*, *> ?: continue
            val args = try {
                @Suppress("UNCHECKED_CAST")
                AI_MAPPER.readValue(function["arguments"]?.toString()?.ifEmpty { "{}" } ?: "{}", Any::class.java) as? Map<String, Any?> ?: emptyMap()
            } catch (e: RuntimeException) {
                emptyMap()
            }
            calls += ToolCall(call["id"]?.toString().orEmpty(), function["name"]?.toString().orEmpty(), args)
        }
        val refusal = message["refusal"]
        return finishWith(request, message["content"]?.toString().orEmpty(), usage, data["model"]?.toString() ?: request.model, latency, calls, refusal != null && refusal != "" && refusal != false)
    }
}

/** 시험이 정한 답·오류를 차례로 주는 단계. */
sealed interface FakeStep {
    class Answer(val response: LlmResponse) : FakeStep

    class Failure(val error: ProviderError) : FakeStep

    class Compute(val make: (LlmRequest) -> LlmResponse) : FakeStep
}

/**
 * 외부 없는 제공자. 정한 답([steps])이 없으면 마지막 메시지 앞 120자(줄 안의 공백은 하나로, 줄 사이는 「 · 」로)를 되돌리는 결정적 답을
 * 준다. usage 는 글자 수(입력 = 시스템 + 메시지 글자 수, 출력 = 답 글자 수).
 */
@AdapterSpec(fake = true, name = "fake")
class FakeProvider(options: Map<String, Any?>, account: AccountRef) : KitAdapter(options, account), LlmProvider {
    val steps = mutableListOf<FakeStep>()
    val requests = mutableListOf<LlmRequest>()

    fun script(vararg more: FakeStep): FakeProvider = also { steps += more }

    override fun complete(request: LlmRequest): LlmResponse {
        guardEffect("제공자 complete")
        requests += request
        if (steps.isNotEmpty()) {
            return when (val step = steps.removeAt(0)) {
                is FakeStep.Failure -> throw step.error
                is FakeStep.Answer -> step.response
                is FakeStep.Compute -> step.make(request)
            }
        }
        val prompt = request.system + request.messages.joinToString("") { it.content }
        val last = request.messages.lastOrNull()?.content.orEmpty()
        var text = last.lines().map { line -> line.trim().split(Regex("\\s+")).filter { it.isNotEmpty() }.joinToString(" ") }.filter { it.isNotEmpty() }.joinToString(" · ").take(120)
        if (request.responseSchema != null) text = AI_MAPPER.writeValueAsString(mapOf("summary" to text))
        text = text.take(request.maxTokens)
        return finish(request, text, Usage(prompt.length.toLong(), text.length.toLong()), request.model, 0, emptyList(), false)
    }
}
