package kr.co.sandcorp.kit.example

import jakarta.persistence.EntityManager
import jakarta.servlet.http.Cookie
import kr.co.sandcorp.kit.audit.AuditContexts
import kr.co.sandcorp.kit.auth.Clients
import kr.co.sandcorp.kit.auth.SigningKeys
import kr.co.sandcorp.kit.auth.testing.TestKeys
import kr.co.sandcorp.kit.core.clock.KitClock
import kr.co.sandcorp.kit.core.tenancy.Membership
import kr.co.sandcorp.kit.core.tenancy.Principal
import kr.co.sandcorp.kit.core.tenancy.TenantRef
import kr.co.sandcorp.kit.core.tenancy.TenantRuntime
import kr.co.sandcorp.kit.core.tenancy.TenantService
import kr.co.sandcorp.kit.example.booking.Booking
import kr.co.sandcorp.kit.example.booking.Course
import kr.co.sandcorp.kit.example.booking.Student
import kr.co.sandcorp.kit.mcp.ArgSpec
import kr.co.sandcorp.kit.mcp.ArgType
import kr.co.sandcorp.kit.mcp.McpTools
import kr.co.sandcorp.kit.mcp.Tool
import kr.co.sandcorp.kit.perm.Role
import kr.co.sandcorp.kit.perm.RoleAssignment
import org.junit.jupiter.api.AfterEach
import org.springframework.beans.factory.annotation.Autowired
import org.springframework.boot.test.context.SpringBootTest
import org.springframework.boot.test.context.TestConfiguration
import org.springframework.boot.webmvc.test.autoconfigure.AutoConfigureMockMvc
import org.springframework.context.annotation.Bean
import org.springframework.context.annotation.Import
import org.springframework.http.HttpMethod
import org.springframework.http.MediaType
import org.springframework.jdbc.core.JdbcTemplate
import org.springframework.mock.web.MockHttpSession
import org.springframework.security.crypto.password.PasswordEncoder
import org.springframework.test.web.servlet.MockMvc
import org.springframework.test.web.servlet.MvcResult
import org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get
import org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post
import org.springframework.test.web.servlet.request.MockMvcRequestBuilders.request
import org.springframework.transaction.PlatformTransactionManager
import org.springframework.transaction.support.TransactionTemplate
import tools.jackson.databind.json.JsonMapper
import java.net.URI
import java.net.URLDecoder
import java.time.Instant
import java.time.OffsetDateTime

const val MCP_RESOURCE = "https://api.example/mcp"
const val API_RESOURCE = "https://api.example/api"

/** 전송 벡터의 도구 둘 — `read_thing`(스코프 `thing.read`, `n > 10` 이면 도구 오류 `too_big`)·`write_thing`. */
@TestConfiguration
class McpVectorTools {
    @Bean
    fun vectorTools(): McpTools = McpTools {
        val n = listOf(ArgSpec("n", ArgType.Whole(), default = 1L))
        listOf(
            Tool("read_thing", "thing.read", n, "read", readOnly = true) { _, args ->
                val value = args.long("n")!!
                if (value > 10) throw kr.co.sandcorp.kit.core.errors.Rejected("too big", code = "too_big")
                mapOf("n" to value)
            },
            Tool("write_thing", "thing.write", n, "write") { _, args -> mapOf("n" to args.long("n")) },
        )
    }
}

/**
 * MCP 전체 길 시험 틀 — 인가 서버가 서명한 Bearer 토큰으로 `/mcp` 를 부른다(MockMvc). 스프링 문맥 하나를 서브클래스가 나눠 쓴다.
 * 자원은 `https://api.example/mcp`(MCP)와 `/api`(다른 자원). 토큰은 PKCE 코드 흐름으로 받는다.
 */
@SpringBootTest(
    properties = [
        "spring.datasource.url=jdbc:h2:mem:example_mcp;DB_CLOSE_DELAY=-1",
        "sandcorp.kit.auth.server-secret=mcp-server-secret",
        "sandcorp.kit.auth.key-encryption-key=mcp-key-encryption-key",
        "sandcorp.kit.auth.modes=session,authorization_server",
        "sandcorp.kit.auth.issuer=https://api.example",
        "sandcorp.kit.auth.resources[0]=$MCP_RESOURCE",
        "sandcorp.kit.auth.resources[1]=$API_RESOURCE",
        "sandcorp.kit.auth.scopes=booking.read,booking.update,booking.update_any,thing.read,thing.write",
        "sandcorp.kit.mcp.resource=$MCP_RESOURCE",
        "sandcorp.kit.mcp.allowed-origins=https://claude.ai",
        "sandcorp.kit.mcp.server-name=kit-vectors",
        "sandcorp.kit.mcp.server-version=1.0.0",
    ],
)
@AutoConfigureMockMvc
@Import(McpVectorTools::class)
abstract class McpStack {
    @Autowired lateinit var mvc: MockMvc

    @Autowired lateinit var jdbc: JdbcTemplate

    @Autowired lateinit var tenants: TenantService

    @Autowired lateinit var em: EntityManager

    @Autowired lateinit var transactions: PlatformTransactionManager

    @Autowired lateinit var clients: Clients

    @Autowired lateinit var keys: SigningKeys

    @Autowired lateinit var encoder: PasswordEncoder

    protected val mapper: JsonMapper = JsonMapper.builder().build()
    private val redirect = "https://app.example/cb"
    private var clientReady = false

    protected fun tx(block: () -> Unit) = TransactionTemplate(transactions).executeWithoutResult { block() }

    @AfterEach
    fun resetTenant() = TenantRuntime.reset()

    /** 표를 비우고 서명 키·클라이언트를 다시 둔다. */
    protected fun wipe() {
        listOf(
            "kit_mcp_usedconfirmtoken", "kit_audit_event", "kit_audit_chain_head", "booking_booking", "booking_student", "booking_course",
            "kit_auth_authorizationcode", "kit_auth_refreshtoken", "kit_auth_refreshtokenfamily", "kit_auth_consent", "kit_auth_grantversion", "kit_auth_oauthclient",
            "kit_auth_loginfailure", "kit_auth_signingkey", "kit_perm_roleassignment", "kit_core_membership", "app_user",
        ).forEach { jdbc.update("delete from $it") }
        jdbc.update("delete from kit_perm_role where tenant_id is not null")
        jdbc.update("delete from kit_core_tenant where slug in ('hanbit','dasom')")
        TestKeys.install(keys)
        clients.create("claude", listOf(redirect), listOf("booking.read", "booking.update", "booking.update_any", "thing.read", "thing.write"), firstParty = true)
    }

    protected fun tenant(slug: String, name: String): TenantRef = tenants.create(slug, name).ref()

    /** 사용자 + 그 테넌트 멤버십(+역할). 사용자 id 는 [user] 그대로. */
    protected fun member(tenant: TenantRef, user: String, role: String): Long {
        jdbc.update("INSERT INTO app_user (id, username, email, password_hash, active) VALUES (?, ?, ?, ?, TRUE)", user, user, "$user@example.test", encoder.encode("비밀번호-$user-1234"))
        val membership = tenants.addMembership(tenant.id, user)
        tx {
            val found = em.createQuery("select r from Role r where r.key = :k and r.tenantId is null", Role::class.java).setParameter("k", role).singleResult
            em.persist(RoleAssignment(null, membership.id!!, found.id!!, null, KitClock.now()))
        }
        return membership.id!!
    }

    protected fun <T> asSystem(tenant: TenantRef, block: () -> T): T =
        TenantRuntime.with(tenant) { AuditContexts.with(Principal.system(tenantId = tenant.id)) { block() } }

    protected fun course(tenant: TenantRef, name: String, instructor: Long?): Long = asSystem(tenant) {
        var id = 0L
        tx { id = Course(name = name, instructor = instructor?.let { em.find(Membership::class.java, it) }).also { em.persist(it) }.id!! }
        id
    }

    protected fun booking(tenant: TenantRef, course: Long, student: String, phone: String, startsAt: String?): Long = asSystem(tenant) {
        var id = 0L
        tx {
            val who = Student(name = student, phone = phone).also { em.persist(it) }
            id = Booking(course = em.find(Course::class.java, course), student = who, startsAt = startsAt?.let { OffsetDateTime.parse(it).toInstant() }).also { em.persist(it) }.id!!
        }
        id
    }

    private fun csrf(builder: org.springframework.test.web.servlet.request.MockHttpServletRequestBuilder) = builder.cookie(Cookie("csrftoken", "t-1")).header("X-CSRFToken", "t-1")

    protected fun login(user: String): MockHttpSession {
        val session = MockHttpSession()
        mvc.perform(
            csrf(post("/kit/auth/login/")).session(session).contentType(MediaType.APPLICATION_JSON).content("""{"username":"$user","password":"비밀번호-$user-1234"}"""),
        ).andReturn().response.also { check(it.status == 200) { "로그인 실패 ${it.status} ${it.contentAsString}" } }
        return session
    }

    private fun query(location: String) = URI.create(location).rawQuery.split('&').associate { it.substringBefore('=') to URLDecoder.decode(it.substringAfter('='), Charsets.UTF_8) }

    /** PKCE 코드 흐름으로 [resource] 용 액세스 토큰을 받는다. */
    protected fun token(session: MockHttpSession, tenantSlug: String, scope: String, resource: String = MCP_RESOURCE): String {
        val (verifier, challenge) = TestKeys.pkcePair()
        val authorize: MvcResult = mvc.perform(
            get("/oauth/authorize").session(session).header("X-Tenant", tenantSlug).param("response_type", "code").param("client_id", "claude").param("redirect_uri", redirect)
                .param("state", "s-1").param("scope", scope).param("resource", resource).param("code_challenge", challenge).param("code_challenge_method", "S256"),
        ).andReturn()
        check(authorize.response.status == 302) { "인가 실패 ${authorize.response.status} ${authorize.response.contentAsString}" }
        val back = query(authorize.response.getHeader("Location")!!)
        val result = mvc.perform(
            post("/oauth/token").param("grant_type", "authorization_code").param("code", back.getValue("code")).param("redirect_uri", redirect)
                .param("client_id", "claude").param("code_verifier", verifier).param("resource", resource),
        ).andReturn()
        check(result.response.status == 200) { "토큰 실패 ${result.response.status} ${result.response.contentAsString}" }
        return mapper.readTree(result.response.contentAsString).get("access_token").asString()
    }

    /** `/mcp` 에 JSON 본문을 보낸다. */
    protected fun send(
        body: String?,
        token: String?,
        tenantSlug: String = "hanbit",
        method: String = "POST",
        headers: Map<String, String> = emptyMap(),
        path: String = "/mcp",
    ): MvcResult {
        val builder = request(HttpMethod.valueOf(method), path).header("X-Tenant", tenantSlug)
        if (token != null) builder.header("Authorization", "Bearer $token")
        headers.forEach { (name, value) -> builder.header(name, value) }
        if (method == "POST" && body != null) builder.contentType(MediaType.APPLICATION_JSON).content(body)
        return mvc.perform(builder).andReturn()
    }

    protected fun rpc(method: String, params: Map<String, Any?>? = null, id: Any? = 1): String =
        mapper.writeValueAsString(linkedMapOf("jsonrpc" to "2.0", "id" to id, "method" to method).also { if (params != null) it["params"] = params })

    protected fun json(result: MvcResult): Any? = mapper.readValue(result.response.contentAsString, Any::class.java)

    protected fun startsAt(text: String): Instant = OffsetDateTime.parse(text).toInstant()
}
