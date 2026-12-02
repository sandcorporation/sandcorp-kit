package kr.co.sandcorp.kit.core

import kr.co.sandcorp.kit.conformance.ErrorFactory
import kr.co.sandcorp.kit.conformance.Vectors
import kr.co.sandcorp.kit.core.errors.ErrorBoundary
import kr.co.sandcorp.kit.core.errors.KitConfigError
import kr.co.sandcorp.kit.core.errors.KitErrorAnswered
import kr.co.sandcorp.kit.core.errors.KitException
import kr.co.sandcorp.kit.core.errors.KitOpsAlert
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.TestFactory
import tools.jackson.databind.JsonNode

class ErrorVectorsTest {
    private val keys = setOf("class", "args", "kwargs")

    /** 이 티켓 범위에 아직 없는 모듈의 오류 클래스(다른 티켓이 더한다) — 벡터가 가리키는 모듈 접두어. */
    private fun pending(path: String) = ErrorFactory.moduleOf(path).let { it in ErrorFactory.LATER_MODULES || it in ErrorFactory.OUT_OF_SCOPE }

    private fun answer(vector: String) = Vectors.load(vector).tests(keys, skip = { c ->
        if (pending(c["class"]!!.asString())) "모듈 오류는 그 모듈 티켓 몫: ${c["class"]!!.asString()}" else null
    }) { case ->
        val events = mutableListOf<Any>()
        val error = ErrorFactory.build(case.node)
        val answer = ErrorBoundary { events += it }.httpAnswer(error as KitException)
        val actual = mapOf(
            "status" to answer.status.toLong(),
            "body" to answer.body,
            "headers" to answer.headers,
            "security" to error.security,
            "signal" to events.count { it is KitErrorAnswered }.toLong(),
        )
        assertEquals(Vectors.plain(case.expect), normalize(actual), case.name)
    }

    @TestFactory
    fun errors() = answer("core/errors.json")

    @TestFactory
    fun compatHttp() = answer("core/compat/errors/http.json")

    @TestFactory
    fun configErrors() = Vectors.load("core/config-errors.json").tests(setOf("boundary", "raise")) { case ->
        val events = mutableListOf<Any>()
        val boundary = ErrorBoundary { events += it }
        val raise: JsonNode = case["raise"]!!
        val error = ErrorFactory.build(raise)
        val expect = case.expect
        val actual: Map<String, Any> = when (case["boundary"]!!.asString()) {
            "http" -> {
                val answer = if (error is KitConfigError) boundary.httpConfigAnswer(error) else boundary.httpAnswer(error as KitException)
                mapOf("status" to answer.status.toLong(), "body" to answer.body)
            }
            else -> {
                val exit = boundary.cliExit(error)
                mapOf("returncode" to exit.returnCode.toLong(), "message" to exit.message)
            }
        }
        val alerts = events.filterIsInstance<KitOpsAlert>().map { it.boundary }
        assertEquals((expect["alerts"] as Iterable<JsonNode>).map { it.asString() }, alerts)
        for ((key, value) in actual) assertEquals(Vectors.plain(expect[key]), normalize(value), key)
    }

    /** JSON 으로 읽은 기대값과 비교하려고 Int→Long 으로 맞춘다. */
    private fun normalize(value: Any?): Any? = when (value) {
        is Map<*, *> -> value.entries.associate { it.key to normalize(it.value) }
        is List<*> -> value.map { normalize(it) }
        is Int -> value.toLong()
        else -> value
    }
}
