package kr.co.sandcorp.kit.mcp

import kr.co.sandcorp.kit.core.errors.Unauthenticated
import kr.co.sandcorp.kit.core.tenancy.Principal
import kr.co.sandcorp.kit.core.tenancy.TenantRuntime
import kr.co.sandcorp.kit.core.tenancy.Via
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.Test

/** 전송 층 — 주체 해석기(`PRINCIPAL_RESOLVER`)·앞단 검사. 키트 Bearer 길은 벡터·시나리오가 본다. */
class McpEndpointTest : McpHarness() {
    private var resolver: PrincipalResolver? = null

    private fun endpoint() = McpEndpoint(server(), { settings }, errors, recorder, null, { resolver })

    private fun post(body: String, origin: String? = null, version: String? = null, method: String = "POST") =
        McpHttpRequest(method, origin, body.length.toLong(), version, body.toByteArray(), null, null, "req-1")

    private fun listCall() = """{"jsonrpc":"2.0","id":1,"method":"tools/list"}"""

    private fun serve(request: McpHttpRequest): McpHttpResponse = TenantRuntime.with(hanbit) { endpoint().serve(request) }

    @Test
    fun `해석기가 있으면 토큰 없이 주체가 정해지고 via 는 mcp 로 고정된다`() {
        registry.register(simple("reads", "thing.read") { ctx, _ -> mapOf("via" to ctx.principal.via.wire, "access" to (ctx.access == null)) })
        resolver = PrincipalResolver { Principal("app", "u9", kr.co.sandcorp.kit.core.tenancy.PrincipalKind.USER, Via.WEB, userId = "u9", tenantId = hanbit.id, scopes = setOf("thing.read")) }
        val answer = serve(post("""{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"reads","arguments":{}}}"""))
        assertEquals(200, answer.status)
        assertTrue(answer.body.orEmpty().contains("\"via\":\"mcp\""), answer.body)
        assertTrue(answer.body.orEmpty().contains("\"access\":true"), answer.body)
    }

    @Test
    fun `해석기의 키트 오류는 그 응답을 그대로 쓴다`() {
        resolver = PrincipalResolver { throw Unauthenticated("로그인이 필요하다") }
        val answer = serve(post(listCall()))
        assertEquals(401, answer.status)
        assertTrue(answer.body.orEmpty().contains("unauthenticated"))
    }

    @Test
    fun `해석기의 그 밖의 예외는 500 internal_error - 내용 없이 알림 한 건`() {
        resolver = PrincipalResolver { error("자격 증명 hunter2") }
        val answer = serve(post(listCall()))
        assertEquals(500, answer.status)
        assertTrue(answer.body.orEmpty().contains("internal_error"))
        assertTrue(!answer.body.orEmpty().contains("hunter2"))
        assertEquals(1, alerts.size)
    }

    @Test
    fun `해석기가 준 주체의 테넌트가 요청 문맥과 다르면 403 tenant_forbidden`() {
        resolver = PrincipalResolver { Principal("app", "u9", kr.co.sandcorp.kit.core.tenancy.PrincipalKind.USER, Via.WEB, tenantId = "01OTHERTENANT0000000000000", scopes = setOf("thing.read")) }
        val answer = serve(post(listCall()))
        assertEquals(403, answer.status)
        assertTrue(answer.body.orEmpty().contains("tenant_forbidden"))
    }

    @Test
    fun `주체의 테넌트가 없으면 대조하지 않고 통과한다 - 서비스 주체`() {
        resolver = PrincipalResolver { Principal.system(Via.MCP) }
        assertEquals(200, serve(post(listCall())).status)
    }

    @Test
    fun `앞단 검사 - 405 Allow, Origin 403 과 보안 기록, 버전 400`() {
        resolver = PrincipalResolver { Principal.system(Via.MCP) }
        val get = serve(post("", method = "GET"))
        assertEquals(405, get.status)
        assertEquals("POST", get.headers["Allow"])
        settings = settings.copy(allowedOrigins = listOf("https://claude.ai"))
        assertEquals(403, serve(post(listCall(), origin = "https://evil.example")).status)
        assertEquals("mcp.origin", securityRows().single()["ACTION"])
        assertEquals(200, serve(post(listCall(), origin = "https://claude.ai")).status)
        assertEquals(400, serve(post(listCall(), version = "1999-01-01")).status)
    }

    @Test
    fun `알림만 담긴 POST 는 202 빈 본문`() {
        resolver = PrincipalResolver { Principal.system(Via.MCP) }
        val answer = serve(post("""{"jsonrpc":"2.0","method":"notifications/initialized"}"""))
        assertEquals(202, answer.status)
        assertEquals(null, answer.body)
    }
}
