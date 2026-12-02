package kr.co.sandcorp.kit.mcp

import kr.co.sandcorp.kit.core.errors.InvalidCursor
import kr.co.sandcorp.kit.core.errors.InvalidFilter
import kr.co.sandcorp.kit.core.listing.CursorSigner
import kr.co.sandcorp.kit.core.listing.HmacCursorSigner
import kr.co.sandcorp.kit.core.listing.ListSpec
import kr.co.sandcorp.kit.core.tenancy.TenantRuntime
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertNotNull
import org.junit.jupiter.api.Assertions.assertNull
import org.junit.jupiter.api.Test
import org.junit.jupiter.api.assertThrows
import org.springframework.beans.factory.annotation.Autowired
import org.springframework.transaction.support.TransactionTemplate

/** `ListSpec.runKeyset` — 동점(같은 정렬 값)·내림차순·키 하나씩 이어 붙이기, 그리고 cursor 서명. */
class KeysetTest : McpHarness() {
    @Autowired lateinit var signer: CursorSigner

    private fun spec() = ListSpec(em, Student::class.java, listOf("name"), search = listOf("name"), filters = mapOf("name" to listOf("exact")), sorts = listOf("name"))

    private fun walk(sort: String, size: Int): List<Pair<String, Long>> {
        val seen = mutableListOf<Pair<String, Long>>()
        var cursor: String? = null
        do {
            val page = TenantRuntime.with(hanbit) {
                TransactionTemplate(transactions).execute { spec().runKeyset(emptySet(), if (sort.isEmpty()) emptyMap() else mapOf("sort" to sort), cursor, size, signer) }
            }
            seen += page.items.map { it["name"] as String to it["id"] as Long }
            cursor = page.nextCursor
        } while (cursor != null)
        return seen
    }

    private fun seed() = TenantRuntime.with(hanbit) {
        listOf("b", "a", "b", "c", "a", "b").forEach { name -> tx { em.persist(Student(name = name, phone = "p", accessCodeHash = "h")) } }
    }

    @Test
    fun `동점은 id 오름차순으로 가르고 쪽 크기와 무관하게 모든 행을 한 번씩 본다`() {
        seed()
        val expected = walk("name", 100)
        assertEquals(listOf("a", "a", "b", "b", "b", "c"), expected.map { it.first })
        assertEquals(expected.map { it.second }, expected.sortedWith(compareBy({ it.first }, { it.second })).map { it.second })
        for (size in 1..4) assertEquals(expected, walk("name", size), "쪽 크기 $size")
    }

    @Test
    fun `내림차순도 같은 규칙 - 동점은 여전히 id 오름차순`() {
        seed()
        val expected = walk("-name", 100)
        assertEquals(listOf("c", "b", "b", "b", "a", "a"), expected.map { it.first })
        assertEquals(6, expected.size)
        assertEquals(expected.filter { it.first == "b" }.map { it.second }.sorted(), expected.filter { it.first == "b" }.map { it.second }) // 동점은 id 오름차순
        for (size in 1..4) assertEquals(expected, walk("-name", size), "쪽 크기 $size")
    }

    @Test
    fun `마지막 쪽은 next_cursor 가 없고 total 은 cursor 와 무관하다`() {
        seed()
        val first = TenantRuntime.with(hanbit) { TransactionTemplate(transactions).execute { spec().runKeyset(emptySet(), emptyMap(), null, 4, signer) } }
        assertNotNull(first.nextCursor)
        assertEquals(6, first.total)
        val last = TenantRuntime.with(hanbit) { TransactionTemplate(transactions).execute { spec().runKeyset(emptySet(), emptyMap(), first.nextCursor, 4, signer) } }
        assertNull(last.nextCursor)
        assertEquals(6, last.total)
        assertEquals(2, last.items.size)
    }

    @Test
    fun `limit 와 모르는 인자는 invalid_filter - 위조·다른 쿼리의 cursor 는 invalid_cursor`() {
        seed()
        fun run(params: Map<String, String>, cursor: String? = null, limit: Int = 2) =
            TenantRuntime.with(hanbit) { TransactionTemplate(transactions).execute { spec().runKeyset(emptySet(), params, cursor, limit, signer) } }
        assertThrows<InvalidFilter> { run(emptyMap(), limit = 0) }
        assertThrows<InvalidFilter> { run(emptyMap(), limit = 201) }
        assertThrows<InvalidFilter> { run(mapOf("page" to "2")) }
        val cursor = run(emptyMap()).nextCursor
        assertThrows<InvalidCursor> { run(mapOf("q" to "a"), cursor) }
        assertThrows<InvalidCursor> { run(emptyMap(), "$cursor-x") }
        assertThrows<InvalidCursor> { run(emptyMap(), "eyJxIjoiMCIsInYiOlsxXX0:forged:sig") }
        assertThrows<InvalidCursor> { run(emptyMap(), cursor!!.dropLast(1) + (if (cursor.last() != 'A') "A" else "B")) }
    }

    @Test
    fun `서명 - 같은 비밀만 검증하고 끝 글자 하나만 바뀌어도 거부`() {
        val one = HmacCursorSigner("s1")
        val token = one.sign("{\"q\":\"x\"}")
        assertEquals("{\"q\":\"x\"}", one.verify(token))
        assertNull(HmacCursorSigner("s2").verify(token))
        assertNull(one.verify(token.dropLast(1) + (if (token.last() != 'A') "A" else "B")))
        assertNull(one.verify("no-dot"))
        assertNull(one.verify(".sig"))
    }
}
