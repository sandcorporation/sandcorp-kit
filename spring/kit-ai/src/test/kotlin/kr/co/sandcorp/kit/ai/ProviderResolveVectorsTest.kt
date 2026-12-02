package kr.co.sandcorp.kit.ai

import kr.co.sandcorp.kit.conformance.Vectors
import kr.co.sandcorp.kit.core.ext.AccountConfig
import kr.co.sandcorp.kit.core.ext.KitAdapter
import kr.co.sandcorp.kit.core.ext.adapterSpec
import org.junit.jupiter.api.AfterEach
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertThrows
import org.junit.jupiter.api.DynamicTest
import org.junit.jupiter.api.TestFactory
import org.springframework.boot.data.jpa.test.autoconfigure.DataJpaTest
import java.math.BigDecimal

/** 제공자 해석 보존 계약(`core/compat/ai-provider/resolve.json`) — 이름→어댑터, 계정 옵션, 경로 점검 E001·E002, 연결 목록의 ai 항목. */
@DataJpaTest
class ProviderResolveVectorsTest : AiHarness() {
    @AfterEach
    fun reset() {
        props.adapters = emptyMap()
    }

    private fun prices(node: tools.jackson.databind.JsonNode?): Map<String, Price> =
        node?.properties()?.associate { (name, row) -> name to Price(BigDecimal(row["input"].asString()), BigDecimal(row["output"].asString()), BigDecimal((row["cached"] ?: row["input"]).asString())) } ?: emptyMap()

    private fun routes(node: tools.jackson.databind.JsonNode?): Map<String, List<String>> =
        node?.properties()?.associate { (purpose, names) -> purpose to names.toList().map { it.asString() } } ?: emptyMap()

    @TestFactory
    fun `제공자 해석 벡터`(): List<DynamicTest> = Vectors.load("core/compat/ai-provider/resolve.json").tests(setOf("op", "provider", "account", "routes", "prices")) { case ->
        world {
            val expect = case.expect
            when (case["op"]!!.asString()) {
                "resolve" -> {
                    val name = case["provider"]!!.asString()
                    props.adapters = mapOf(AiSlots.NAME to listOf("anthropic", "openai").associateWith { mapOf("default" to AccountConfig(id = "$it-test", options = mapOf("API_KEY" to "k"), tenants = "*")) })
                    if (expect["error"] != null) {
                        assertThrows(RuntimeException::class.java) { resolver.resolve(AiSlots.PROVIDER, name) }
                    } else {
                        val adapter = resolver.resolve(AiSlots.PROVIDER, name) as KitAdapter
                        assertEquals(expect["adapter"].asString(), adapterSpec(adapter.javaClass)?.name)
                    }
                }
                "options" -> {
                    val name = case["provider"]!!.asString()
                    val account = case["account"]!!.properties().associate { it.key to it.value.asString() }
                    props.adapters = mapOf(AiSlots.NAME to mapOf(name to mapOf("default" to AccountConfig(id = "$name-test", options = account, tenants = "*"))))
                    val adapter = resolver.resolve(AiSlots.PROVIDER, name) as KitAdapter
                    expect.properties().forEach { (key, value) -> assertEquals(value.asString(), adapter.option(key)) }
                }
                "check" -> {
                    val config = AiSettings(routes = routes(case["routes"]), prices = prices(case["prices"]))
                    assertEquals(expect["ids"].toList().map { it.asString() }.sorted(), AiChecks.routes(config, resolver).sorted())
                }
                "connections" -> {
                    val config = AiSettings(routes = routes(case["routes"]), prices = prices(case["prices"]))
                    val got = aiConnections(config, resolver).map { mapOf("name" to it.name, "status" to it.status, "purposes" to it.detail["purposes"], "models" to it.detail["models"]) }
                    assertEquals(Vectors.plain(expect["ai"]), got)
                }
                else -> error("모르는 op")
            }
        }
    }
}
