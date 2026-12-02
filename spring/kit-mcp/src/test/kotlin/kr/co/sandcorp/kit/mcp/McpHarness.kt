package kr.co.sandcorp.kit.mcp

import jakarta.persistence.EntityManager
import kr.co.sandcorp.kit.audit.AuditContexts
import kr.co.sandcorp.kit.audit.AuditRecorder
import kr.co.sandcorp.kit.core.clock.KitClock
import kr.co.sandcorp.kit.core.errors.ErrorBoundary
import kr.co.sandcorp.kit.core.tenancy.Principal
import kr.co.sandcorp.kit.core.tenancy.PrincipalKind
import kr.co.sandcorp.kit.core.tenancy.TenantRef
import kr.co.sandcorp.kit.core.tenancy.TenantRuntime
import kr.co.sandcorp.kit.core.tenancy.TenantService
import kr.co.sandcorp.kit.core.tenancy.Via
import org.junit.jupiter.api.AfterEach
import org.junit.jupiter.api.BeforeEach
import org.springframework.beans.factory.annotation.Autowired
import org.springframework.boot.data.jpa.test.autoconfigure.DataJpaTest
import org.springframework.jdbc.core.JdbcTemplate
import org.springframework.transaction.PlatformTransactionManager
import org.springframework.transaction.annotation.Propagation
import org.springframework.transaction.annotation.Transactional
import org.springframework.transaction.support.TransactionTemplate
import tools.jackson.databind.json.JsonMapper

/** mcp 시험 틀 — 도구·설정·주체를 시험마다 바꿔 [McpServer] 를 직접 부른다(토큰·HTTP 없이). */
@DataJpaTest
@Transactional(propagation = Propagation.NOT_SUPPORTED)
abstract class McpHarness {
    @Autowired lateinit var em: EntityManager

    @Autowired lateinit var jdbc: JdbcTemplate

    @Autowired lateinit var transactions: PlatformTransactionManager

    @Autowired lateinit var tenants: TenantService

    @Autowired lateinit var recorder: AuditRecorder

    @Autowired lateinit var errors: ErrorBoundary

    @Autowired lateinit var confirm: ConfirmTokens

    protected val mapper: JsonMapper = JsonMapper.builder().build()
    protected lateinit var hanbit: TenantRef
    protected var settings = McpSettings(resource = "https://api.example/mcp")
    protected var registry = ToolRegistry()
    protected var hook: CallAudit? = null
    protected var proposals: ProposalQueue? = null
    protected var random: () -> Double = { 0.5 }
    protected val alerts get() = McpTestApp.alerts

    @BeforeEach
    fun seedWorld() {
        listOf("kit_audit_event", "kit_audit_chain_head", "kit_mcp_usedconfirmtoken", "kit_testapp_student", "kit_core_tenant").forEach { jdbc.update("delete from $it") }
        hanbit = tenants.create("hanbit", "한빛").ref()
        settings = McpSettings(resource = "https://api.example/mcp")
        registry = ToolRegistry()
        hook = null
        proposals = null
        random = { 0.5 }
        McpTestApp.alerts.clear()
    }

    @AfterEach
    fun resetTenant() = TenantRuntime.reset()

    protected fun tx(block: () -> Unit) = TransactionTemplate(transactions).executeWithoutResult { block() }

    protected fun server() = McpServer(registry, { settings }, confirm, recorder, errors, { hook }, proposals, random = { random() })

    protected fun principal(vararg scopes: String, user: String = "u1") =
        Principal("kit:test", user, PrincipalKind.USER, Via.MCP, userId = user, tenantId = hanbit.id, scopes = scopes.toSet(), display = user)

    protected fun context(principal: Principal) = ToolContext(principal, hanbit, KitClock.clock(), "req-1")

    protected fun request(id: Any?, method: String, params: Map<String, Any?>? = null): Map<String, Any?> =
        linkedMapOf<String, Any?>("jsonrpc" to "2.0", "id" to id, "method" to method).also { if (params != null) it["params"] = params }

    /** 도구 호출 하나 — 응답(JSON-RPC 메시지)을 돌려준다. 스코프 거부는 [ScopeChallenge] 가 난다. */
    protected fun call(server: McpServer, principal: Principal, tool: String, arguments: Map<String, Any?> = emptyMap(), version: String = LATEST_VERSION): Map<String, Any?> =
        TenantRuntime.with(hanbit) {
            AuditContexts.with(principal) {
                server.handle(request(1, "tools/call", mapOf("name" to tool, "arguments" to arguments)), Session(context(principal), version))!!
            }
        }

    @Suppress("UNCHECKED_CAST")
    protected fun resultOf(message: Map<String, Any?>): Map<String, Any?> = message["result"] as Map<String, Any?>

    @Suppress("UNCHECKED_CAST")
    protected fun structured(message: Map<String, Any?>): Map<String, Any?> = resultOf(message)["structuredContent"] as Map<String, Any?>

    /** `mcp.tool.called` 감사 행의 `meta`(최신순이 아니라 쓴 순서). */
    @Suppress("UNCHECKED_CAST")
    protected fun auditRows(): List<Map<String, Any?>> =
        jdbc.queryForList("SELECT meta, result, via, kind, target_type, target_id FROM kit_audit_event WHERE action = 'mcp.tool.called' ORDER BY id").map { row ->
            (mapper.readValue(row["META"] as String, Map::class.java) as Map<String, Any?>) + mapOf("_result" to row["RESULT"], "_via" to row["VIA"], "_kind" to row["KIND"], "_target" to "${row["TARGET_TYPE"]}:${row["TARGET_ID"]}")
        }

    protected fun securityRows(): List<Map<String, Any?>> = jdbc.queryForList("SELECT action, meta FROM kit_audit_event WHERE kind = 'security' ORDER BY id")

    protected fun simple(name: String = "echo", scope: String = "thing.read", readOnly: Boolean = false, block: Handler = { _, args -> mapOf("n" to args["n"]) }) =
        Tool(name, scope, listOf(ArgSpec("n", ArgType.Whole(), default = 1L), ArgSpec("password", ArgType.Text(), default = ""), ArgSpec("memo", ArgType.Text(), default = "")), "test", readOnly = readOnly, handler = block)
}
