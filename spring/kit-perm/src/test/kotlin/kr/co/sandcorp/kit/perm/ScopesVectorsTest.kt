package kr.co.sandcorp.kit.perm

import kr.co.sandcorp.kit.conformance.Vectors
import kr.co.sandcorp.kit.core.scopes.Scopes
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.TestFactory

/** `perm/scopes.json` — 스코프 문법·보유 판단·위임 상한(부분집합)·교집합(토큰 ∩ 역할). */
class ScopesVectorsTest {
    private fun strings(node: tools.jackson.databind.JsonNode?) = node?.toList()?.map { it.asString() }.orEmpty()

    @TestFactory
    fun `스코프 벡터`() = Vectors.load("perm/scopes.json").tests(setOf("op", "value", "held", "scope", "wanted", "a", "b")) { case ->
        val expect = case.expect
        when (val op = case["op"]!!.asString()) {
            "grammar" -> {
                val value = case["value"]!!.asString()
                assertEquals(expect["pattern"]!!.asBoolean(), Scopes.isPattern(value))
                assertEquals(expect["scope"]!!.asBoolean(), Scopes.isScope(value))
            }
            "has" -> assertEquals(expect["allowed"]!!.asBoolean(), Scopes.has(strings(case["held"]), case["scope"]!!.asString()))
            "covers" -> assertEquals(expect["covered"]!!.asBoolean(), Scopes.coversAll(strings(case["held"]), strings(case["wanted"])))
            "intersect" -> assertEquals(strings(expect["scopes"]).sorted(), Scopes.intersect(strings(case["a"]), strings(case["b"])).sorted())
            else -> org.junit.jupiter.api.Assertions.fail("모르는 op $op")
        }
    }
}
