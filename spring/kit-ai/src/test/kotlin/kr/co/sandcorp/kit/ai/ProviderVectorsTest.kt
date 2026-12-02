package kr.co.sandcorp.kit.ai

import kr.co.sandcorp.kit.conformance.Vectors
import kr.co.sandcorp.kit.core.errors.KitException
import kr.co.sandcorp.kit.core.ext.AccountConfig
import kr.co.sandcorp.kit.core.outbound.Network
import kr.co.sandcorp.kit.core.outbound.Stage
import kr.co.sandcorp.kit.core.outbound.allowedOrigins
import kr.co.sandcorp.kit.core.outbound.testing.FakeNetwork
import org.junit.jupiter.api.AfterEach
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.DynamicTest
import org.junit.jupiter.api.TestFactory
import org.springframework.boot.data.jpa.test.autoconfigure.DataJpaTest
import java.math.BigDecimal

/** 제공자(anthropic·openai) 호출 — 녹화 고정본을 가짜 HTTP 로 재생해 `core/compat/outbound/ai.json` 을 돌린다. */
@DataJpaTest
class ProviderVectorsTest : AiHarness() {
    private val recorded = Vectors.path("ai/recorded")

    @AfterEach
    fun reset() {
        props.adapters = emptyMap()
        AiRuntime.network = Network()
        AiRuntime.allow = { emptySet() }
    }

    private fun accounts(extra: Map<String, Map<String, Any?>>) {
        fun options(name: String) = mapOf<String, Any?>("API_KEY" to "key-$name") + (extra[name] ?: emptyMap())
        props.adapters = mapOf(
            AiSlots.NAME to mapOf(
                "anthropic" to mapOf("default" to AccountConfig(id = "anthropic-test", options = options("anthropic"), tenants = "*")),
                "openai" to mapOf("default" to AccountConfig(id = "openai-test", options = options("openai"), tenants = "*")),
            ),
        )
    }

    private fun file(name: String): Pair<Int, ByteArray> {
        val node = Vectors.MAPPER.readTree(java.nio.file.Files.readString(recorded.resolve(name)))
        return node["status"].asInt() to Vectors.MAPPER.writeValueAsBytes(node["body"])
    }

    private fun network(case: kr.co.sandcorp.kit.conformance.VectorCase): FakeNetwork {
        val dns = mutableMapOf<String, List<String>?>("api.anthropic.com" to listOf("93.184.216.34"), "api.openai.com" to listOf("93.184.216.35"))
        case["dns"]?.properties()?.forEach { (host, ips) -> dns[host] = if (ips.isNull) null else ips.toList().map { it.asString() } }
        val net = FakeNetwork(dns)
        val (status, body) = file("anthropic/messages.json")
        net.reply("https://api.anthropic.com/v1/messages", status = status, body = body)
        val (ostatus, obody) = file("openai/chat-completions.json")
        net.reply("https://api.openai.com/v1/chat/completions", status = ostatus, body = obody)
        case["replies"]?.properties()?.forEach { (url, spec) ->
            val (rs, rb) = spec["recorded"]?.let { file(it.asString()) } ?: ((spec["status"]?.asInt() ?: 200) to (spec["text"]?.asString()?.toByteArray() ?: ByteArray(0)))
            val headers = spec["headers"]?.properties()?.associate { it.key to it.value.asString() } ?: emptyMap()
            val fail = when (spec["fail"]?.asString()) {
                "connect" -> Stage.CONNECT
                "body" -> Stage.BODY
                null -> null
                else -> error("모르는 fail")
            }
            val host = java.net.URI(url).host
            if (host.any { it.isLetter() }) net.addHost(host, listOf("93.184.216.34"))
            net.reply(url, status = spec["status"]?.asInt() ?: rs, headers = headers, body = rb, fail = fail)
        }
        return net
    }

    @TestFactory
    fun `제공자 호출 — 대체·불확실·관문 거부`(): List<DynamicTest> = Vectors.load("core/compat/outbound/ai.json").tests(setOf("replies", "dns", "providers", "allow", "was")) { case ->
        world {
            accounts(case["providers"]?.properties()?.associate { (name, value) -> name to value.properties().associate { it.key to it.value.asString() } } ?: emptyMap())
            val net = network(case)
            AiRuntime.network = net.network
            AiRuntime.allow = { allowedOrigins(case["allow"]?.toList()?.map { it.asString() } ?: emptyList()) }
            settings = settings.copy(
                routes = mapOf("remote.summary" to listOf("anthropic:claude-example", "openai:gpt-example")),
                prices = mapOf("anthropic:claude-example" to Price(BigDecimal(3), BigDecimal(15), BigDecimal("0.3")), "openai:gpt-example" to Price(BigDecimal(2), BigDecimal(8), BigDecimal("0.5"))),
            )
            prompts.default(DefaultPrompt("remote.summary", "Summarize {{ text }}"))
            val last = service.run(principal("ai.run"), "remote.summary", mapOf("text" to "오늘 예약"))
            flush()
            val runs = em.createQuery("select r from AiRun r order by r.createdAt, r.id", AiRun::class.java).resultList
            val expect = case.expect
            val want = expect["runs"].toList()
            assertEquals(want.size, runs.size, "runs 수")
            want.zip(runs).forEach { (w, run) ->
                assertEquals(w["provider"].asString(), run.provider)
                assertEquals(w["status"].asString(), run.status.name.lowercase())
                val unit = settings.price(Target(run.provider, run.model))
                val usage = Usage((run.usage["in"] as? Number)?.toLong() ?: 0, (run.usage["out"] as? Number)?.toLong() ?: 0, (run.usage["cached"] as? Number)?.toLong() ?: 0)
                val charged = if (w["charged"].asString() == "ceiling") run.reservedKrw else costKrw(unit, usage, settings.krwPerUsd)
                assertEquals(charged.stripTrailingZeros(), run.costKrw.stripTrailingZeros(), "${run.provider} 과금")
                assertEquals(w["error_code"]?.asString().orEmpty(), run.errorCode)
            }
            val http = try {
                service.raiseFor(em.find(AiRun::class.java, last.id))
                200
            } catch (e: KitException) {
                e.status
            }
            assertEquals(expect["http"].asInt(), http, "http")
            assertEquals(expect["calls"].asInt(), net.calls.size, "calls")
        }
    }
}
