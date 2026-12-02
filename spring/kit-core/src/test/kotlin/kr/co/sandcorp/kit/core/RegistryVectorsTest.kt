package kr.co.sandcorp.kit.core

import kr.co.sandcorp.kit.conformance.ErrorFactory
import kr.co.sandcorp.kit.conformance.Vectors
import kr.co.sandcorp.kit.core.ext.ImproperlyConfigured
import kr.co.sandcorp.kit.core.ext.KitRegistry
import kr.co.sandcorp.kit.core.ext.KitRuntime
import kr.co.sandcorp.kit.core.ext.KitTesting
import org.junit.jupiter.api.AfterEach
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertNull
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.BeforeEach
import org.junit.jupiter.api.TestFactory
import tools.jackson.databind.JsonNode

/** `core/ext/registry.json` — 값은 `{id, meta}`, identity 는 id, validate 는 「id 가 ok 로 시작」. */
class RegistryVectorsTest {
    @BeforeEach
    fun on() {
        KitRuntime.testing = true
        KitRuntime.seal()
    }

    @AfterEach
    fun off() {
        KitRuntime.reset()
    }

    private fun value(node: JsonNode) = mapOf("id" to node["id"].asString(), "meta" to node["meta"].asString())

    private fun entries(registry: KitRegistry<String, Map<String, String>>): List<List<String>> =
        registry.all().map { (key, v) -> listOf(key, v.getValue("id"), v.getValue("meta")) }

    private fun expectedEntries(node: JsonNode) = (node as Iterable<JsonNode>).map { row -> (row as Iterable<JsonNode>).map { it.asString() } }

    private fun run(registry: KitRegistry<String, Map<String, String>>, steps: JsonNode) {
        for (step in steps as Iterable<JsonNode>) {
            when (val op = step["op"].asString()) {
                "register" -> registry.register(step["key"].asString(), value(step["value"]), replace = step["replace"]?.asBoolean() ?: false)
                "get" -> assertNull(registry[step["key"].asString()])
                "seal" -> KitRuntime.resealForTest()
                "override" -> {
                    val given = step["entries"].properties().associate { it.key to value(it.value) }
                    registry.override(given, clear = step["clear"]?.asBoolean() ?: false).use { handle ->
                        handle.open()
                        step["entries_inside"]?.let { assertEquals(expectedEntries(it), entries(registry)) }
                    }
                }
                "nested_wrong_order" -> {
                    val outer = registry.override(emptyMap()).open()
                    val inner = registry.override(emptyMap()).open()
                    try {
                        outer.close()
                    } finally {
                        inner.close()
                        outer.close()
                    }
                }
                else -> error("모르는 op: $op")
            }
        }
    }

    @TestFactory
    fun registry() = Vectors.load("core/ext/registry.json").tests(setOf("steps", "testing")) { case ->
        KitTesting.isolated {
            KitTesting.unsealed {
                val registry = KitRegistry<String, Map<String, String>>(
                    "vector.registry",
                    identity = { it["id"] },
                    validate = { key, v -> if (!v.getValue("id").startsWith("ok")) throw ImproperlyConfigured("$key: id 가 ok 로 시작하지 않는다") },
                )
                KitRuntime.testing = case["testing"]?.asBoolean() ?: true
                val expect = case.expect
                if (!expect.has("error")) {
                    run(registry, case["steps"]!!)
                    assertEquals(expectedEntries(expect["entries"]), entries(registry))
                } else {
                    val raised = runCatching { run(registry, case["steps"]!!) }.exceptionOrNull()
                    checkNotNull(raised) { "${case.name}: 오류가 나지 않았다" }
                    assertTrue(ErrorFactory.isA(raised, expect["error"].asString()), "${case.name}: ${raised.javaClass.simpleName}")
                    expect["also"]?.let { assertTrue(ErrorFactory.isA(raised, it.asString())) }
                    KitRuntime.testing = true
                    expect["after"]?.let { assertEquals(expectedEntries(it), entries(registry)) }
                }
            }
        }
    }
}
