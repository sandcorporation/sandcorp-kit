package kr.co.sandcorp.kit.audit

import kr.co.sandcorp.kit.conformance.Vectors
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.TestFactory
import java.time.Instant

/** `audit/hash-chain.json`·`audit/nul-replace.json` — 해시 입력(정규 JSON)·`row_hash`·NUL 치환. */
@Suppress("UNCHECKED_CAST")
class AuditVectorsTest {
    @TestFactory
    fun `해시 사슬 벡터`() = Vectors.load("audit/hash-chain.json").tests(setOf("row")) { case ->
        @Suppress("UNCHECKED_CAST")
        val row = Vectors.plain(case["row"]) as Map<String, Any?>
        val built = AuditRow(
            id = row["id"] as String, kind = row["kind"] as String, tenantId = row["tenant"] as String?, at = Instant.parse(row["at"] as String),
            actor = Actor(row["actor_sub"] as String, row["actor_kind"] as String, row["actor_display"] as String, row["via"] as String),
            action = row["action"] as String, targetType = row["target_type"] as String, targetId = row["target_id"] as String,
            changes = row["changes"] as Map<String, Any?>, meta = row["meta"] as Map<String, Any?>,
            requestId = row["request_id"] as String, ip = row["ip"] as String, result = row["result"] as String,
            chain = row["chain"] as String, chainSeq = row["chain_seq"] as Long, prevHash = row["prev_hash"] as String,
        )
        val input = AuditRecorder.hashInput(built)
        assertEquals(row.toSortedMap().toString(), input.toSortedMap().toString(), "해시 입력이 row 와 같다")
        case.expect["canonical"]?.let { assertEquals(it.asString(), AuditJson.canonical(input)) }
        assertEquals(case.expect["row_hash"]!!.asString(), AuditJson.rowHash(input))
    }

    @TestFactory
    fun `NUL 치환 벡터`() = Vectors.load("audit/nul-replace.json").tests(setOf("input", "input_pairs")) { case ->
        val expect = case.expect
        if (case.has("input_pairs")) {
            val pairs = case["input_pairs"]!!.toList().map { it[0]!!.asString() to Vectors.plain(it[1]) }
            val wanted = expect["pairs"]!!.toList().map { it[0]!!.asString() to Vectors.plain(it[1]) }
            assertEquals(wanted, AuditJson.withoutNulPairs(pairs).entries.map { it.key to it.value })
        } else {
            assertEquals(Vectors.plain(expect), AuditJson.withoutNul(Vectors.plain(case["input"])))
        }
    }
}
