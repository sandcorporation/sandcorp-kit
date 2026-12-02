package kr.co.sandcorp.kit.example

import kr.co.sandcorp.kit.core.clock.KitClock
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertFalse
import org.junit.jupiter.api.Assertions.assertNotNull
import org.junit.jupiter.api.Assertions.assertNull
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.Test
import java.time.Instant

/**
 * S04 시나리오 — 학원 앱: 클라이언트(Claude)가 원장 동의로 `resource=…/mcp` 토큰을 받아 initialize → tools/list → `list_bookings`.
 * `/api` 용 토큰은 `/mcp` 에서, `/mcp` 용 토큰은 `/api` 에서 401. 이어서 cursor 로 두 쪽 넘기기·위조 cursor·다른 학원 예약 `not_found`·허용 목록 밖 필드 거부,
 * 메모·시간 고치기를 미리보기 → 확인 토큰 → 실행, 인자 바꿔치기·재사용·301초 뒤 만료 거부.
 */
class McpScenarioTest : McpStack() {
    private var b1 = 0L
    private var b9 = 0L
    private lateinit var owner: String
    private lateinit var apiToken: String

    private fun world() {
        wipe()
        val hanbit = tenant("hanbit", "한빛 수학학원")
        val dasom = tenant("dasom", "다솜 영어학원")
        val teacher = member(hanbit, "owner", "owner")
        member(dasom, "stranger", "owner")
        val math = course(hanbit, "수학 1반", teacher)
        val english = course(dasom, "영어 1반", null)
        b1 = booking(hanbit, math, "가상 학생 1", "010-0000-0001", "2026-03-02T10:00:00+09:00")
        booking(hanbit, math, "가상 학생 2", "010-0000-0002", null)
        booking(hanbit, math, "가상 학생 3", "010-0000-0003", "2026-03-01T10:00:00+09:00")
        b9 = booking(dasom, english, "가상 학생 9", "010-0000-0009", null)
        val session = login("owner")
        owner = token(session, "hanbit", "booking.read booking.update")
        apiToken = token(session, "hanbit", "booking.read", API_RESOURCE)
    }

    private fun tool(name: String, arguments: Map<String, Any?>, token: String = owner): Map<String, Any?> {
        val body = json(send(rpc("tools/call", mapOf("name" to name, "arguments" to arguments)), token)) as Map<*, *>
        @Suppress("UNCHECKED_CAST")
        return (body["result"] as Map<String, Any?>?) ?: error("$body")
    }

    @Suppress("UNCHECKED_CAST")
    private fun structured(result: Map<String, Any?>) = result["structuredContent"] as Map<String, Any?>

    @Test
    fun `claude 가 initialize 도구 목록 list_bookings 를 부르고 자원이 다른 토큰은 401`() {
        KitClock.fixed(Instant.parse("2026-03-01T00:00:00Z")) {
            world()
            val init = json(send(rpc("initialize", mapOf("protocolVersion" to "2025-11-25", "capabilities" to emptyMap<String, Any>(), "clientInfo" to mapOf("name" to "claude", "version" to "1"))), owner)) as Map<*, *>
            assertEquals("kit-vectors", ((init["result"] as Map<*, *>)["serverInfo"] as Map<*, *>)["name"])
            val list = ((json(send(rpc("tools/list"), owner)) as Map<*, *>)["result"] as Map<*, *>)["tools"] as List<*>
            assertEquals(listOf("get_booking", "list_bookings", "update_booking"), list.map { (it as Map<*, *>)["name"] }.filter { (it as String).endsWith("booking") || it == "list_bookings" }.sortedBy { it as String })
            val updateSchema = (list.first { (it as Map<*, *>)["name"] == "update_booking" } as Map<*, *>)["inputSchema"] as Map<*, *>
            assertEquals(setOf("id", "memo", "starts_at", "confirm_token"), (updateSchema["properties"] as Map<*, *>).keys)
            assertEquals(false, updateSchema["additionalProperties"])
            val bookings = structured(tool("list_bookings", emptyMap()))
            assertEquals(3, (bookings["items"] as List<*>).size)
            assertEquals(3, (bookings["total"] as Number).toInt())
            assertEquals(401, send(rpc("tools/list"), apiToken).response.status)
            assertEquals(401, send(null, owner, method = "GET", path = "/api/bookings").response.status) // /mcp 용 토큰은 /api 에서 401
        }
    }

    @Test
    fun `cursor 로 두 쪽을 넘기고 위조 cursor 와 다른 학원 예약은 거부된다`() {
        KitClock.fixed(Instant.parse("2026-03-01T00:00:00Z")) {
            world()
            val first = structured(tool("list_bookings", mapOf("page_size" to 2)))
            assertEquals(2, (first["items"] as List<*>).size)
            assertNotNull(first["next_cursor"])
            val second = structured(tool("list_bookings", mapOf("page_size" to 2, "cursor" to first["next_cursor"])))
            assertEquals(1, (second["items"] as List<*>).size)
            assertNull(second["next_cursor"])
            assertEquals("invalid_cursor", structured(tool("list_bookings", mapOf("cursor" to "위조.서명")))["error"])
            assertEquals("not_found", structured(tool("get_booking", mapOf("id" to b9)))["error"])
            assertEquals("invalid_filter", structured(tool("list_bookings", mapOf("filter" to mapOf("memo" to "x"))))["error"])
            val course = (structured(tool("get_booking", mapOf("id" to b1))))
            assertEquals("수학 1반", course["course__name"])
            assertFalse(course.containsKey("student__phone")) // 읽기 스코프가 없는 연락처는 목록·단건 어디서도 없다
        }
    }

    @Test
    fun `메모·시간 고치기는 미리보기 뒤 확인 토큰으로 한 번만 실행되고 바꿔치기·재사용·만료는 거부된다`() {
        KitClock.fixed(Instant.parse("2026-03-01T00:00:00Z")) { clock ->
            world()
            val ask = structured(tool("update_booking", mapOf("id" to b1, "memo" to "보강", "starts_at" to "2026-03-03T10:00:00+09:00")))
            assertEquals("confirm_required", ask["status"])
            @Suppress("UNCHECKED_CAST")
            val changes = (ask["preview"] as Map<String, Any?>)["changes"] as Map<String, Map<String, Any?>>
            assertEquals("", changes.getValue("memo")["from"])
            assertEquals("보강", changes.getValue("memo")["to"])
            assertEquals("2026-03-02T01:00:00Z", changes.getValue("starts_at")["from"])
            assertEquals(Instant.parse("2026-03-03T01:00:00Z"), Instant.parse(changes.getValue("starts_at")["to"] as String))
            // 바꿔치기
            val swapped = tool("update_booking", mapOf("id" to b1, "memo" to "다른 메모", "starts_at" to "2026-03-03T10:00:00+09:00", "confirm_token" to ask["confirm_token"]))
            assertEquals("invalid_confirm_token", structured(swapped)["error"])
            // 실행 — 한 번만
            val done = tool("update_booking", mapOf("id" to b1, "memo" to "보강", "starts_at" to "2026-03-03T10:00:00+09:00", "confirm_token" to ask["confirm_token"]))
            assertEquals(false, done["isError"])
            assertEquals("보강", structured(done)["memo"])
            val reused = tool("update_booking", mapOf("id" to b1, "memo" to "보강", "starts_at" to "2026-03-03T10:00:00+09:00", "confirm_token" to ask["confirm_token"]))
            assertEquals("invalid_confirm_token", structured(reused)["error"])
            // 만료(301초)
            val late = structured(tool("update_booking", mapOf("id" to b1, "memo" to "늦음")))
            clock.advance(301)
            assertEquals("invalid_confirm_token", structured(tool("update_booking", mapOf("id" to b1, "memo" to "늦음", "confirm_token" to late["confirm_token"])))["error"])
            // 감사: 확정된 변경 1건 + 확인 발급·거부 행, 비밀 값 없음
            val rows = jdbc.queryForList("SELECT meta FROM kit_audit_event WHERE action = 'mcp.tool.called' ORDER BY id").map { it["META"] as String }
            assertTrue(rows.any { it.contains("\"outcome\":\"confirm_issued\"") })
            assertTrue(rows.any { it.contains("\"outcome\":\"ok\"") })
            assertTrue(rows.none { it.contains(ask["confirm_token"] as String) })
            assertEquals("보강", jdbc.queryForObject("select memo from booking_booking where id = ?", String::class.java, b1))
            // 업무 변경 감사(타임라인)는 MCP 가 행위자 — 확정한 한 번만 남는다
            assertEquals(1, jdbc.queryForObject("select count(*) from kit_audit_event where target_type = 'booking' and target_id = ? and via = 'mcp'", Int::class.java, b1.toString()))
        }
    }

    @Test
    fun `상태·수업·금액은 MCP 로 바꾸지 않는다 - 허용 목록 밖 키는 invalid_args`() {
        KitClock.fixed(Instant.parse("2026-03-01T00:00:00Z")) {
            world()
            val body = json(send(rpc("tools/call", mapOf("name" to "update_booking", "arguments" to mapOf("id" to b1, "status" to "confirmed"))), owner)) as Map<*, *>
            assertEquals(-32602, ((body["error"] as Map<*, *>)["code"] as Number).toInt())
            assertEquals("confirmed".let { "requested" }, jdbc.queryForObject("select status from booking_booking where id = ?", String::class.java, b1))
        }
    }
}
