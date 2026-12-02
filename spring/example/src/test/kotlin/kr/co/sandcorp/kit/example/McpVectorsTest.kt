package kr.co.sandcorp.kit.example

import kr.co.sandcorp.kit.conformance.Vectors
import kr.co.sandcorp.kit.core.clock.KitClock
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.DynamicTest
import org.junit.jupiter.api.Test
import org.junit.jupiter.api.TestFactory
import java.time.Instant

/** `spec/vectors/mcp/2025-11-25/transport.json`·`model-tools.json` — 인가 서버가 서명한 토큰으로 `/mcp` 를 부른다. */
class McpVectorsTest : McpStack() {
    private val transport = Vectors.load("mcp/2025-11-25/transport.json")
    private val modelTools = Vectors.load("mcp/2025-11-25/model-tools.json")

    @Suppress("UNCHECKED_CAST")
    private fun plain(node: tools.jackson.databind.JsonNode?) = Vectors.plain(node)

    private fun checkRpc(expected: Any?, actual: Any?) {
        if (expected is List<*>) {
            val list = actual as List<*>
            assertEquals(expected.size, list.size, "$actual")
            expected.indices.forEach { checkRpc(expected[it], list[it]) }
            return
        }
        @Suppress("UNCHECKED_CAST")
        val want = expected as Map<String, Any?>

        @Suppress("UNCHECKED_CAST")
        val got = actual as Map<String, Any?>
        assertEquals("2.0", got["jsonrpc"])
        fun norm(value: Any?): Any? = when (value) {
            is Map<*, *> -> value.entries.associate { (k, v) -> k to norm(v) }
            is List<*> -> value.map(::norm)
            is Int -> value.toLong()
            else -> value
        }
        assertEquals(want["id"], got["id"].let { if (it is Int) it.toLong() else it }, "$got")
        when {
            "error_code" in want -> assertEquals((want["error_code"] as Number).toInt(), ((got["error"] as Map<*, *>)["code"] as Number).toInt(), "$got")
            "tool_names" in want -> assertEquals(want["tool_names"], ((got["result"] as Map<*, *>)["tools"] as List<*>).map { (it as Map<*, *>)["name"] }, "$got")
            "structured" in want -> {
                val result = got["result"] as Map<*, *>
                assertEquals(want["is_error"], result["isError"], "$got")
                assertEquals(norm(want["structured"]), norm(result["structuredContent"]), "$got")
                assertEquals("text", ((result["content"] as List<*>)[0] as Map<*, *>)["type"])
            }
            else -> assertEquals(norm(want["result"]), norm(got["result"]), "$got")
        }
    }

    @TestFactory
    fun `전송 벡터`(): List<DynamicTest> {
        val fx = transport.fixtures
        val world = lazy {
            wipe()
            val hanbit = tenant("hanbit", "한빛")
            member(hanbit, "agent", "owner")
            val session = login("agent")
            plain(fx.get("tokens")).let { it as Map<*, *> }.mapKeys { it.key as String }.mapValues { (_, spec) ->
                spec as Map<*, *>
                token(session, "hanbit", spec["scope"] as String, spec["aud"] as String)
            }
        }
        return transport.tests(setOf("method", "headers", "token", "body", "raw", "pad_bytes")) { c ->
            val tokens = world.value
            val expect = c.expect
            val method = c["method"]?.asString() ?: "POST"
            @Suppress("UNCHECKED_CAST")
            val headers = (plain(c["headers"]) as Map<String, String>? ?: emptyMap())
            val raw = c["raw"]?.asString()
            val body = (raw ?: Vectors.MAPPER.writeValueAsString(plain(c["body"]))) + " ".repeat(c["pad_bytes"]?.asInt() ?: 0)
            val response = send(body, c["token"]?.takeIf { !it.isNull }?.let { tokens.getValue(it.asString()) }, method = method, headers = headers)
            val status = response.response
            assertEquals(expect.get("status").asInt(), status.status, status.contentAsString)
            if (expect.get("empty").asBoolean()) assertEquals("", status.contentAsString)
            expect.get("kit_error")?.takeIf { !it.isNull }?.let { assertEquals(it.asString(), (json(response) as Map<*, *>)["error"]) }
            expect.get("www_authenticate")?.takeIf { !it.isNull }?.let { assertTrue(status.getHeader("WWW-Authenticate")!!.contains(it.asString()), "${status.getHeader("WWW-Authenticate")}") }
            expect.get("jsonrpc")?.takeIf { !it.isNull }?.let { checkRpc(plain(it), json(response)) }
        }
    }

    private fun resolve(value: Any?, ids: Map<String, Long>, answers: List<Map<String, Any?>>): Any? = when {
        value is Map<*, *> -> value.entries.associate { (k, v) -> k to resolve(v, ids, answers) }
        value is List<*> -> value.map { resolve(it, ids, answers) }
        value is String && value.startsWith("$") -> {
            val kind = value.substring(1).substringBefore(':')
            val ref = value.substringAfter(':')
            if (kind == "id") {
                ids.getValue(ref)
            } else {
                val earlier = answers[ref.toInt()]
                when (kind) {
                    "cursor" -> earlier["next_cursor"]
                    "tamper" -> (earlier["next_cursor"] as String).let { it.dropLast(1) + (if (it.last() != 'A') "A" else "B") }
                    else -> earlier["confirm_token"]
                }
            }
        }
        else -> value
    }

    private fun subset(expected: Any?, actual: Any?) {
        if (expected is Map<*, *>) {
            val got = actual as Map<*, *>
            expected.forEach { (key, one) ->
                assertTrue(got.containsKey(key), "$key in $got")
                subset(one, got[key])
            }
        } else if (expected is Number && actual is Number) {
            assertEquals(expected.toLong(), actual.toLong())
        } else {
            assertEquals(expected, actual)
        }
    }

    @TestFactory
    fun `모델 도구 벡터`(): List<DynamicTest> = modelTools.tests(setOf("steps")) { c ->
        KitClock.fixed(Instant.parse("2026-03-01T00:00:00Z")) { clock ->
            wipe()
            val fx = modelTools.fixtures
            val hanbit = tenant("hanbit", "한빛 수학학원")
            val dasom = tenant("dasom", "다솜 영어학원")
            val tenantOf = mapOf("hanbit" to hanbit, "dasom" to dasom)
            val memberships = (plain(fx.get("members")) as Map<*, *>).entries.associate { (key, spec) ->
                spec as Map<*, *>
                key as String to member(tenantOf.getValue(spec["tenant"] as String), key, spec["role"] as String)
            }
            val courses = (plain(fx.get("courses")) as Map<*, *>).entries.associate { (key, spec) ->
                spec as Map<*, *>
                key as String to course(tenantOf.getValue(spec["tenant"] as String), spec["name"] as String, (spec["instructor"] as String?)?.let { memberships.getValue(it) })
            }
            val courseTenant = (plain(fx.get("courses")) as Map<*, *>).entries.associate { (key, spec) -> key as String to tenantOf.getValue((spec as Map<*, *>)["tenant"] as String) }
            val ids = (plain(fx.get("bookings")) as Map<*, *>).entries.withIndex().associate { (n, entry) ->
                val spec = entry.value as Map<*, *>
                val course = spec["course"] as String
                entry.key as String to booking(courseTenant.getValue(course), courses.getValue(course), spec["student"] as String, "010-0000-000$n", spec["starts_at"] as String?)
            }
            val names = ids.entries.associate { it.value to it.key }
            val sessions = (plain(fx.get("members")) as Map<*, *>).keys.associate { it as String to login(it) }
            val tokens = (plain(fx.get("tokens")) as Map<*, *>).entries.associate { (name, spec) ->
                spec as Map<*, *>
                name as String to token(sessions.getValue(spec["member"] as String), "hanbit", spec["scope"] as String)
            }
            val answers = mutableListOf<Map<String, Any?>>()
            @Suppress("UNCHECKED_CAST")
            val steps = plain(c["steps"]) as List<Map<String, Any?>>
            for (step in steps) {
                clock.advance(((step["advance"] as Number?) ?: 0).toLong())
                val arguments = resolve(step["arguments"], ids, answers)
                val call = rpc("tools/call", mapOf("name" to step["tool"], "arguments" to arguments))
                val body = json(send(call, tokens.getValue((step["token"] as String?) ?: "owner"))) as Map<*, *>
                @Suppress("UNCHECKED_CAST")
                val expect = resolve(step["expect"], ids, answers) as Map<String, Any?>
                if (expect["error_code"] != null) {
                    val error = body["error"] as Map<*, *>
                    assertEquals((expect["error_code"] as Number).toInt(), (error["code"] as Number).toInt(), "$body")
                    assertEquals(expect["fields"], (error["data"] as Map<*, *>)["fields"], "$body")
                    answers += emptyMap()
                    continue
                }
                val result = body["result"] as Map<*, *>
                @Suppress("UNCHECKED_CAST")
                val structured = result["structuredContent"] as Map<String, Any?>
                answers += structured
                if (expect["tool_error"] != null) {
                    assertEquals(true, result["isError"], "$result")
                    assertEquals(expect["tool_error"], structured["error"], "$structured")
                    continue
                }
                assertEquals(false, result["isError"], "$result")
                if (expect["ids"] != null) {
                    assertEquals(expect["ids"], (structured["items"] as List<*>).map { names.getValue(((it as Map<*, *>)["id"] as Number).toLong()) }, "$structured")
                    assertEquals(expect["next"], structured["next_cursor"] != null, "$structured")
                }
                if (expect["structured"] != null) subset(expect["structured"], structured)
            }
        }
    }

    @Test
    fun `벡터 사례 수`() {
        assertEquals(38, transport.cases.size)
        assertEquals(27, modelTools.cases.size)
    }
}
