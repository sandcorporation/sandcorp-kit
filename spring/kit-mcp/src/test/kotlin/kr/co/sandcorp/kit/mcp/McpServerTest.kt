package kr.co.sandcorp.kit.mcp

import kr.co.sandcorp.kit.core.errors.KitConfigError
import kr.co.sandcorp.kit.core.errors.Rejected
import kr.co.sandcorp.kit.core.tenancy.Principal
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertFalse
import org.junit.jupiter.api.Assertions.assertNull
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.Test
import org.junit.jupiter.api.assertThrows

/** spec/modules/mcp.md 「프로토콜」·「감사」·「재확인」·「스코프」 — 서버를 직접 부르는 동작 시험(HTTP 전송은 벡터·시나리오가 본다). */
class McpServerTest : McpHarness() {
    private val reader get() = principal("thing.read")

    // --- 감사 ---

    @Test
    fun `성공 호출은 감사 1건 — 도구 이름·인자·결과·via mcp`() {
        registry.register(simple())
        call(server(), reader, "echo", mapOf("n" to 3))
        val row = auditRows().single()
        assertEquals("ok", row["outcome"])
        assertEquals("echo", row["tool"])
        assertEquals("ok", row["_result"])
        assertEquals("mcp", row["_via"])
        assertEquals("change", row["_kind"])
        assertEquals("kit_mcp.tool:echo", row["_target"])
        assertTrue((row["ms"] as Number).toLong() >= 0)
        assertEquals(3, ((row["args"] as Map<*, *>)["n"] as Number).toInt())
    }

    @Test
    fun `도구 오류는 result isError 이고 감사는 error 로 남는다 - 예외 문장은 내보내지 않는다`() {
        registry.register(simple { _, _ -> throw IllegalStateException("db password=hunter2") })
        val message = call(server(), reader, "echo")
        assertEquals(true, resultOf(message)["isError"])
        assertEquals("internal_error", structured(message)["error"])
        assertFalse(message.toString().contains("hunter2"))
        val row = auditRows().single()
        assertEquals("tool_error", row["outcome"])
        assertEquals("internal_error", row["error"])
        assertEquals("error", row["_result"])
    }

    @Test
    fun `키트 오류는 코드와 fields 를 그대로 내고 설정 오류는 운영 알림`() {
        registry.register(simple("rejects") { _, _ -> throw Rejected("too big", code = "too_big") })
        registry.register(simple("misconfigured") { _, _ -> throw KitConfigError("비밀 설정 값") })
        val failure = structured(call(server(), reader, "rejects"))
        assertEquals("too_big", failure["error"])
        assertEquals("too big", failure["message"])
        assertEquals(emptyMap<String, Any?>(), failure["fields"])
        val config = call(server(), reader, "misconfigured")
        assertEquals("internal_error", structured(config)["error"])
        assertFalse(config.toString().contains("비밀 설정 값"))
        assertEquals(1, alerts.size)
        assertEquals(listOf("tool_error", "tool_error"), auditRows().map { it["outcome"] })
    }

    @Test
    fun `secret 이름의 값은 감사에서 가려진다`() {
        registry.register(simple())
        call(server(), reader, "echo", mapOf("password" to "hunter2", "memo" to "안녕"))
        val args = auditRows().single()["args"] as Map<*, *>
        assertEquals("***", args["password"])
        assertEquals("안녕", args["memo"])
    }

    @Test
    fun `검사에 떨어진 호출은 키만 남기고 값은 모두 별표`() {
        registry.register(simple())
        val message = call(server(), reader, "echo", mapOf("n" to "x", "memo" to "비밀"))
        assertEquals(-32602, ((message["error"]) as Map<*, *>)["code"])
        val row = auditRows().single()
        assertEquals("invalid_args", row["outcome"])
        assertEquals(mapOf("n" to "***", "memo" to "***"), row["args"])
    }

    @Test
    fun `AUDIT_ARGS - 도구 항목이 별표 항목보다 먼저 목록 밖 인자는 len`() {
        registry.register(simple())
        settings = settings.copy(auditArgs = mapOf("echo" to listOf("n"), "*" to emptyList()))
        call(server(), reader, "echo", mapOf("n" to 2, "memo" to "열 글자짜리 메모입니다"))
        val args = auditRows().single()["args"] as Map<*, *>
        assertEquals(2, (args["n"] as Number).toInt())
        assertEquals("***", args["password"]) // 목록 밖이어도 secret 이름은 가림이 먼저
        assertEquals(12, ((args["memo"] as Map<*, *>)["len"] as Number).toInt())
    }

    @Test
    fun `AUDIT_ARGS 별표 항목은 항목 없는 도구에 걸리고 빈 목록은 모든 값을 len 으로`() {
        registry.register(simple("a"))
        registry.register(simple("b"))
        settings = settings.copy(auditArgs = mapOf("a" to listOf("n"), "*" to emptyList()))
        call(server(), reader, "b", mapOf("n" to 2))
        assertEquals(mapOf("len" to 0), (auditRows().single()["args"] as Map<*, *>)["n"])
    }

    @Test
    fun `AUDIT_READ_TOOLS - off 면 읽기 도구 성공만 빠지고 쓰기·실패는 남는다`() {
        registry.register(simple("reads", readOnly = true))
        registry.register(simple("writes", "thing.write"))
        registry.register(simple("fails", readOnly = true) { _, _ -> throw Rejected("x", code = "nope") })
        settings = settings.copy(auditReadTools = "off")
        val all = principal("thing.read", "thing.write")
        call(server(), all, "reads")
        call(server(), all, "writes")
        call(server(), all, "fails")
        assertEquals(listOf("writes", "fails"), auditRows().map { it["tool"] })
    }

    @Test
    fun `AUDIT_READ_TOOLS - 비율이면 난수가 비율보다 작을 때만 남긴다`() {
        registry.register(simple("reads", readOnly = true))
        settings = settings.copy(auditReadTools = "0.25")
        random = { 0.1 }
        call(server(), reader, "reads")
        random = { 0.9 }
        call(server(), reader, "reads")
        assertEquals(1, auditRows().size)
    }

    @Test
    fun `AUDIT_READ_TOOLS 가 틀리면 전부 남기고 운영 알림`() {
        registry.register(simple("reads", readOnly = true))
        settings = settings.copy(auditReadTools = "some")
        call(server(), reader, "reads")
        assertEquals(1, auditRows().size)
        assertEquals(1, alerts.size)
    }

    // --- 스코프 ---

    @Test
    fun `스코프 밖 도구는 ScopeChallenge — 보안 기록만 남고 감사 행은 없다`() {
        registry.register(simple("writes", "thing.write"))
        val challenge = assertThrows<ScopeChallenge> { call(server(), reader, "writes") }
        assertEquals("thing.write", challenge.scope)
        assertEquals(FORBIDDEN, (challenge.response["error"] as Map<*, *>)["code"])
        assertEquals(emptyList<Any>(), auditRows())
        assertEquals("thing.write", securityRows().single()["ACTION"])
    }

    @Test
    fun `스코프 판정은 인자 검사보다 먼저 응답한다`() {
        registry.register(simple("writes", "thing.write"))
        assertThrows<ScopeChallenge> { call(server(), reader, "writes", mapOf("n" to "x")) }
    }

    @Test
    fun `tools list - visible 은 거르고 all 은 전부, 잘못된 값은 visible 로 닫고 알린다`() {
        registry.register(simple("reads", "thing.read"))
        registry.register(simple("writes", "thing.write"))
        fun names(): List<String> {
            val result = resultOf(server().handle(request(1, "tools/list"), Session(context(reader), LATEST_VERSION))!!)
            return (result["tools"] as List<*>).map { (it as Map<*, *>)["name"] as String }
        }
        assertEquals(listOf("reads"), names())
        settings = settings.copy(list = "all")
        assertEquals(listOf("reads", "writes"), names())
        settings = settings.copy(list = "weird")
        assertEquals(listOf("reads"), names())
        assertEquals(1, alerts.size)
        settings = settings.copy(list = "all")
        assertThrows<ScopeChallenge> { call(server(), reader, "writes") } // tools/call 검사는 어느 쪽이든 그대로
    }

    // --- 호출 문맥 ---

    @Test
    fun `state 는 호출마다 새 사전이고 컨텍스트 문자열에 토큰이 없다`() {
        val seen = mutableListOf<Map<String, Any?>>()
        registry.register(
            simple { ctx, _ ->
                seen += ctx.state.toMap()
                ctx.state["mark"] = "x"
                mapOf("ctx" to ctx.toString())
            },
        )
        call(server(), reader, "echo")
        call(server(), reader, "echo")
        assertEquals(listOf(emptyMap<String, Any?>(), emptyMap<String, Any?>()), seen)
    }

    // --- confirm="app" ---

    @Test
    fun `confirm app - 토큰을 ctx 로 넘기고 처리기를 한 번 부른다 - 확인 행·사용 기록이 없고 감사에 토큰 값이 없다`() {
        var received: String? = "unset"
        var calls = 0
        registry.register(
            Tool("pay", "thing.read", listOf(ArgSpec("n", ArgType.Whole(), default = 1L)), "p", confirm = Confirm.APP, confirmDescription = "결제 확인") { ctx, _ ->
                calls++
                received = ctx.confirmToken
                mapOf("ok" to true)
            },
        )
        val schema = (registry.find("pay")!!.inputSchema()["properties"] as Map<*, *>)[CONFIRM_ARG] as Map<*, *>
        assertEquals("결제 확인", schema["description"])
        val message = call(server(), reader, "pay", mapOf("confirm_token" to "app-secret-token"))
        assertEquals(false, resultOf(message)["isError"])
        assertEquals("app-secret-token", received)
        assertEquals(1, calls)
        assertEquals(0L, jdbc.queryForObject("select count(*) from kit_mcp_usedconfirmtoken", Long::class.java))
        assertFalse(auditRows().single().toString().contains("app-secret-token"))
        assertEquals("ok", auditRows().single()["outcome"])
        call(server(), reader, "pay")
        assertNull(received)
        val bad = call(server(), reader, "pay", mapOf("confirm_token" to 5))
        assertEquals(mapOf("confirm_token" to listOf("invalid_args")), ((bad["error"] as Map<*, *>)["data"] as Map<*, *>)["fields"])
        assertEquals(2, calls)
    }

    @Test
    fun `confirm 이 아닌 도구에 confirm_token 을 보내면 모르는 키로 거부`() {
        registry.register(simple())
        val message = call(server(), reader, "echo", mapOf("confirm_token" to "x"))
        assertEquals(mapOf("confirm_token" to listOf("invalid_args")), ((message["error"] as Map<*, *>)["data"] as Map<*, *>)["fields"])
    }

    // --- CALL_AUDIT ---

    private class Hook : CallAudit {
        val events = mutableListOf<String>()
        var onBegin: (Tool, ToolContext, Map<String, Any?>, String) -> Any? = { _, _, _, stage -> "handle-$stage" }
        var onFinish: (Any?, String, String?) -> Unit = { _, _, _ -> }
        val args = mutableListOf<Map<String, Any?>>()

        override fun begin(entry: Tool, context: ToolContext, arguments: Map<String, Any?>, stage: String): Any? {
            events += "begin:${entry.name}:$stage"
            args += arguments
            return onBegin(entry, context, arguments, stage)
        }

        override fun finish(handle: Any?, context: ToolContext, outcome: String, code: String?) {
            events += "finish:$handle:$outcome:$code"
            onFinish(handle, outcome, code)
        }
    }

    @Test
    fun `CALL_AUDIT - 한 쌍이 키트 행을 대신하고 스코프 거부에도 finish 를 받는다`() {
        val hook = Hook().also { this.hook = it }
        registry.register(simple())
        registry.register(simple("writes", "thing.write"))
        call(server(), reader, "echo", mapOf("password" to "pw"))
        assertThrows<ScopeChallenge> { call(server(), reader, "writes") }
        assertEquals(listOf("begin:echo:call", "finish:handle-call:ok:null", "begin:writes:call", "finish:handle-call:denied:insufficient_scope"), hook.events)
        assertEquals(emptyList<Any>(), auditRows())
        assertEquals("***", hook.args.first()["password"]) // 훅은 가린 사본을 받는다
        assertEquals(1, securityRows().size) // 보안 기록은 그대로
    }

    @Test
    fun `CALL_AUDIT - 확인 도구는 첫 호출이 preview 단계 두 번째가 call 단계`() {
        val hook = Hook().also { this.hook = it }
        registry.register(Tool("change", "thing.read", listOf(ArgSpec("n", ArgType.Whole(), default = 1L)), "c", confirm = Confirm.KIT) { _, _ -> mapOf("done" to true) })
        val first = structured(call(server(), reader, "change", mapOf("n" to 1)))
        assertEquals("confirm_required", first["status"])
        call(server(), reader, "change", mapOf("n" to 1, "confirm_token" to first["confirm_token"]))
        assertEquals(listOf("begin:change:preview", "finish:handle-preview:confirm_issued:null", "begin:change:call", "finish:handle-call:ok:null"), hook.events)
    }

    @Test
    fun `CALL_AUDIT begin 이 예외면 도구를 실행하지 않고 내부 오류 - 키트 감사 행이 대신 남는다`() {
        var ran = false
        val hook = Hook().also { it.onBegin = { _, _, _, _ -> error("down") } }.also { this.hook = it }
        registry.register(simple { _, _ -> ran = true; mapOf<String, Any?>() })
        val message = call(server(), reader, "echo")
        assertEquals(INTERNAL_ERROR, (message["error"] as Map<*, *>)["code"])
        assertFalse(ran)
        assertEquals(listOf("begin:echo:call"), hook.events) // finish 는 불리지 않는다
        val row = auditRows().single()
        assertEquals("audit_failed", row["outcome"])
        assertEquals("call_audit_failed", row["error"])
        assertEquals("begin_failed", row["call_audit"])
        assertEquals(1, alerts.size)
    }

    @Test
    fun `CALL_AUDIT finish 가 예외여도 응답은 그대로 - 읽기 도구도 샘플링 없이 키트 행이 남는다`() {
        Hook().also { it.onFinish = { _, _, _ -> error("down") } }.also { this.hook = it }
        registry.register(simple("reads", readOnly = true))
        settings = settings.copy(auditReadTools = "off")
        val message = call(server(), reader, "reads", mapOf("n" to 4))
        assertEquals(false, resultOf(message)["isError"])
        val row = auditRows().single()
        assertEquals("ok", row["outcome"])
        assertEquals("finish_failed", row["call_audit"])
    }

    // --- 사람 승인 ---

    @Test
    fun `approval human - 실행하지 않고 승인 큐에 제안한다 - 큐가 없으면 내부 오류와 운영 알림`() {
        var ran = false
        val proposed = mutableListOf<Triple<String, String, Map<String, Any?>>>()
        registry.register(Tool("refund", "thing.read", listOf(ArgSpec("n", ArgType.Whole(), default = 1L)), "r", humanApproval = true, action = "payments.refund") { _, _ -> ran = true; null })
        val missing = call(server(), reader, "refund", mapOf("n" to 2))
        assertEquals("internal_error", structured(missing)["error"])
        assertEquals(1, alerts.size)
        proposals = ProposalQueue { principal, action, payload -> proposed += Triple(principal.sub, action, payload); "p-1" }
        val message = call(server(), reader, "refund", mapOf("n" to 2))
        assertEquals(mapOf("status" to "pending_approval", "proposal_id" to "p-1"), structured(message))
        assertEquals(listOf(Triple("u1", "payments.refund", mapOf<String, Any?>("n" to 2L))), proposed)
        assertFalse(ran)
        assertEquals(listOf("tool_error", "pending_approval"), auditRows().map { it["outcome"] })
    }

    // --- 확인 토큰 ---

    @Test
    fun `purgeUsed 는 만료가 지난 사용 기록만 지운다`() {
        registry.register(Tool("change", "thing.read", listOf(ArgSpec("n", ArgType.Whole(), default = 1L)), "c", confirm = Confirm.KIT) { _, _ -> mapOf("done" to true) })
        val token = structured(call(server(), reader, "change"))["confirm_token"]
        call(server(), reader, "change", mapOf("confirm_token" to token))
        assertEquals(1L, jdbc.queryForObject("select count(*) from kit_mcp_usedconfirmtoken", Long::class.java))
        assertEquals(0, confirm.purgeUsed())
        kr.co.sandcorp.kit.core.clock.KitClock.fixed(kr.co.sandcorp.kit.core.clock.KitClock.now().plusSeconds(400)) { assertEquals(1, confirm.purgeUsed()) }
    }

    @Test
    fun `확인 토큰 거부 사유는 보안 기록에만 남고 응답에는 없다`() {
        registry.register(Tool("change", "thing.read", listOf(ArgSpec("n", ArgType.Whole(), default = 1L)), "c", confirm = Confirm.KIT) { _, _ -> mapOf("done" to true) })
        val token = structured(call(server(), reader, "change"))["confirm_token"] as String
        val answer = call(server(), reader, "change", mapOf("confirm_token" to token, "n" to 2))
        assertEquals("invalid_confirm_token", structured(answer)["error"])
        assertFalse(answer.toString().contains("args"))
        assertEquals("mcp.confirm", securityRows().single()["ACTION"])
        assertEquals("denied", auditRows().last()["outcome"])
    }

    // --- 등록 ---

    @Test
    fun `등록 검사 - 이름·예약 인자·스코프·승인·확인 조합`() {
        fun tool(name: String = "ok_tool", scope: String = "thing.read", args: List<ArgSpec> = emptyList(), confirm: Confirm = Confirm.NONE, preview: Handler? = null, human: Boolean = false, action: String = "") =
            Tool(name, scope, args, "d", confirm = confirm, preview = preview, humanApproval = human, action = action) { _, _ -> null }
        registry.register(tool())
        assertThrows<KitConfigError> { registry.register(tool()) } // 겹침
        assertThrows<KitConfigError> { registry.register(tool(name = "bad name")) }
        assertThrows<KitConfigError> { registry.register(tool(name = "x".repeat(65))) }
        assertThrows<KitConfigError> { registry.register(tool("a", args = listOf(ArgSpec(CONFIRM_ARG, ArgType.Text())))) }
        assertThrows<KitConfigError> { registry.register(tool("b", scope = "thing.*")) }
        assertThrows<KitConfigError> { registry.register(tool("c", human = true)) }
        assertThrows<KitConfigError> { registry.register(tool("d", human = true, action = "x.y", confirm = Confirm.KIT)) }
        assertThrows<KitConfigError> { registry.register(tool("e", confirm = Confirm.APP, preview = { _, _ -> null })) }
    }

    @Test
    fun `입력 스키마 - additionalProperties false 와 확인 도구의 confirm_token`() {
        val schema = Tool("s", "thing.read", listOf(ArgSpec("n", ArgType.Whole(1, 5), required = true), ArgSpec("note", ArgType.Text(max = 10), nullable = true)), "d", confirm = Confirm.KIT) { _, _ -> null }.inputSchema()
        assertEquals(false, schema["additionalProperties"])
        assertEquals(listOf("n"), schema["required"])
        val properties = schema["properties"] as Map<*, *>
        assertEquals(setOf("n", "note", CONFIRM_ARG), properties.keys)
        assertEquals(mapOf("type" to "integer", "minimum" to 1L, "maximum" to 5L), properties["n"])
    }

    @Test
    fun `Principal 문맥 - 도구 문맥의 principal 은 호출 주체 그대로`() {
        var seen: Principal? = null
        registry.register(simple { ctx, _ -> seen = ctx.principal; mapOf<String, Any?>() })
        call(server(), reader, "echo")
        assertEquals(reader, seen)
    }
}
