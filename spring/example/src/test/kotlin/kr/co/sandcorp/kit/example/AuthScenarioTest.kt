package kr.co.sandcorp.kit.example

import jakarta.persistence.EntityManager
import jakarta.servlet.http.Cookie
import kr.co.sandcorp.kit.auth.Clients
import kr.co.sandcorp.kit.auth.Grants
import kr.co.sandcorp.kit.auth.SigningKeys
import kr.co.sandcorp.kit.auth.testing.TestKeys
import kr.co.sandcorp.kit.core.tenancy.TenantRef
import kr.co.sandcorp.kit.core.tenancy.TenantService
import kr.co.sandcorp.kit.perm.Role
import kr.co.sandcorp.kit.perm.RoleAssignment
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertNotNull
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.BeforeEach
import org.junit.jupiter.api.Test
import org.springframework.beans.factory.annotation.Autowired
import org.springframework.boot.test.context.SpringBootTest
import org.springframework.boot.webmvc.test.autoconfigure.AutoConfigureMockMvc
import org.springframework.http.MediaType
import org.springframework.jdbc.core.JdbcTemplate
import org.springframework.mock.web.MockHttpSession
import org.springframework.security.crypto.password.PasswordEncoder
import org.springframework.test.web.servlet.MockMvc
import org.springframework.test.web.servlet.MvcResult
import org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get
import org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post
import org.springframework.test.web.servlet.result.MockMvcResultMatchers.header
import org.springframework.test.web.servlet.result.MockMvcResultMatchers.jsonPath
import org.springframework.test.web.servlet.result.MockMvcResultMatchers.status
import org.springframework.transaction.PlatformTransactionManager
import org.springframework.transaction.support.TransactionTemplate
import tools.jackson.databind.json.JsonMapper
import java.net.URI
import java.net.URLDecoder

/**
 * S03 시나리오 — 학원 앱: 원장이 세션으로 로그인하고, 같은 앱의 클라이언트가 인가 코드(PKCE)로 토큰을 받아 API 를 부른다.
 * 토큰은 키트 인가 서버가 서명하고 같은 앱의 자원 서버가 검증한다(테넌트·스코프 교집합·회수·`WWW-Authenticate`).
 */
@SpringBootTest(
    properties = [
        "spring.datasource.url=jdbc:h2:mem:example_auth;DB_CLOSE_DELAY=-1",
        "sandcorp.kit.auth.server-secret=scenario-server-secret",
        "sandcorp.kit.auth.key-encryption-key=scenario-key-encryption-key",
        "sandcorp.kit.auth.modes=session,authorization_server",
        "sandcorp.kit.auth.issuer=https://api.academy.test",
        "sandcorp.kit.auth.resources[0]=https://api.academy.test/kit",
        "sandcorp.kit.auth.scopes=booking.read,booking.update",
        "sandcorp.kit.auth.totp-issuer=한빛 학원",
    ],
)
@AutoConfigureMockMvc
class AuthScenarioTest {
    @Autowired lateinit var rejections: BearerRejections

    @Autowired lateinit var mvc: MockMvc

    @Autowired lateinit var jdbc: JdbcTemplate

    @Autowired lateinit var tenants: TenantService

    @Autowired lateinit var em: EntityManager

    @Autowired lateinit var transactions: PlatformTransactionManager

    @Autowired lateinit var clients: Clients

    @Autowired lateinit var grants: Grants

    @Autowired lateinit var keys: SigningKeys

    @Autowired lateinit var encoder: PasswordEncoder

    private val mapper = JsonMapper.builder().build()
    private lateinit var hanbit: TenantRef
    private val redirect = "https://app.academy.test/cb"
    private val resource = "https://api.academy.test/kit"

    @BeforeEach
    fun seed() {
        listOf(
            "kit_auth_authorizationcode", "kit_auth_refreshtoken", "kit_auth_refreshtokenfamily", "kit_auth_consent", "kit_auth_grantversion", "kit_auth_oauthclient",
            "kit_auth_loginfailure", "kit_auth_signingkey", "kit_perm_roleassignment", "kit_core_membership", "app_user",
        ).forEach { jdbc.update("delete from $it") }
        jdbc.update("delete from kit_core_tenant where slug = 'hanbit'")
        TestKeys.install(keys)
        hanbit = tenants.create("hanbit", "한빛 수학학원").ref()
        jdbc.update("INSERT INTO app_user (id, username, email, password_hash, active) VALUES ('kim', 'kim', 'kim@example.test', ?, TRUE)", encoder.encode("원장-비밀번호-1234"))
        val membership = tenants.addMembership(hanbit.id, "kim")
        TransactionTemplate(transactions).executeWithoutResult {
            val role = em.createQuery("select r from Role r where r.key = 'admin' and r.tenantId is null", Role::class.java).singleResult
            em.persist(RoleAssignment(null, membership.id!!, role.id!!, null, kr.co.sandcorp.kit.core.clock.KitClock.now()))
        }
        clients.create("academy-web", listOf(redirect), listOf("booking.read", "booking.update"), firstParty = true)
    }

    private fun csrf(builder: org.springframework.test.web.servlet.request.MockHttpServletRequestBuilder) = builder.cookie(Cookie("csrftoken", "t-1")).header("X-CSRFToken", "t-1")

    private fun login(session: MockHttpSession, password: String = "원장-비밀번호-1234") = mvc.perform(
        csrf(post("/kit/auth/login/")).session(session).contentType(MediaType.APPLICATION_JSON).content("""{"username":"kim","password":"$password"}"""),
    )

    private fun query(location: String) = URI.create(location).rawQuery.split('&').associate { it.substringBefore('=') to URLDecoder.decode(it.substringAfter('='), Charsets.UTF_8) }

    private fun obtainToken(session: MockHttpSession, scope: String = "booking.read"): Map<String, Any?> {
        val (verifier, challenge) = TestKeys.pkcePair()
        val authorize: MvcResult = mvc.perform(
            get("/oauth/authorize").session(session).header("X-Tenant", "hanbit").param("response_type", "code").param("client_id", "academy-web").param("redirect_uri", redirect)
                .param("state", "s-1").param("scope", scope).param("resource", resource).param("code_challenge", challenge).param("code_challenge_method", "S256"),
        ).andExpect(status().isFound).andReturn()
        val back = query(authorize.response.getHeader("Location")!!)
        assertEquals("s-1", back["state"])
        val token = mvc.perform(
            post("/oauth/token").param("grant_type", "authorization_code").param("code", back.getValue("code")).param("redirect_uri", redirect)
                .param("client_id", "academy-web").param("code_verifier", verifier).param("resource", resource),
        ).andExpect(status().isOk).andExpect(header().string("Cache-Control", "no-store")).andReturn()
        @Suppress("UNCHECKED_CAST")
        return mapper.readValue(token.response.contentAsString, Map::class.java) as Map<String, Any?>
    }

    @Test
    fun `원장이 로그인해 코드·PKCE 로 토큰을 받고 그 토큰으로 API 를 부른다`() {
        mvc.perform(get("/kit/auth/csrf/")).andExpect(status().isNoContent).andExpect(header().exists("Set-Cookie"))
        val session = MockHttpSession()
        login(session).andExpect(status().isOk).andExpect(jsonPath("$.status").value("ok"))
        mvc.perform(get("/kit/auth/session/").session(session)).andExpect(jsonPath("$.user").value("kim")).andExpect(jsonPath("$.recent_auth").value(true))
        val token = obtainToken(session)
        assertEquals("Bearer", token["token_type"])
        assertNotNull(token["refresh_token"])
        // 토큰의 테넌트 클레임이 문맥이다 — X-Tenant 없이도 `hanbit`. 스코프 = 토큰 스코프 ∩ 원장 역할.
        mvc.perform(get("/kit/perm/me/").header("Authorization", "Bearer ${token["access_token"]}"))
            .andExpect(status().isOk).andExpect(jsonPath("$.tenant").value(hanbit.id)).andExpect(jsonPath("$.scopes[0]").value("booking.read")).andExpect(jsonPath("$.scopes.length()").value(1))
    }

    @Test
    fun `토큰이 없거나 틀리면 401 이고 틀린 토큰에는 보호 자원 메타데이터 주소가 실린다`() {
        mvc.perform(get("/kit/perm/me/")).andExpect(status().isUnauthorized)
        val before = rejections.reasons.size
        mvc.perform(get("/kit/perm/me/").header("Authorization", "Bearer not-a-jwt")).andExpect(status().isUnauthorized).andExpect(jsonPath("$.error").value("invalid_token"))
            .andExpect(header().string("WWW-Authenticate", "Bearer error=\"invalid_token\", resource_metadata=\"https://api.academy.test/.well-known/oauth-protected-resource/kit\""))
        assertEquals(listOf("malformed"), rejections.reasons.drop(before)) // 거절 사유 훅 — 401 직전에 한 번, 닫힌 목록의 사유
        mvc.perform(get("/.well-known/oauth-protected-resource/kit")).andExpect(status().isOk).andExpect(jsonPath("$.resource").value(resource))
            .andExpect(jsonPath("$.authorization_servers[0]").value("https://api.academy.test"))
    }

    @Test
    fun `로그인 실패는 같은 오류로 답하고 CSRF 없는 쓰기는 거부된다`() {
        val session = MockHttpSession()
        login(session, "틀린-비밀번호").andExpect(status().isUnauthorized).andExpect(jsonPath("$.error").value("invalid_credentials"))
        mvc.perform(post("/kit/auth/login/").session(session).contentType(MediaType.APPLICATION_JSON).content("""{"username":"kim","password":"x"}"""))
            .andExpect(status().isForbidden).andExpect(jsonPath("$.error").value("csrf_failed"))
    }

    @Test
    fun `grant 를 회수하면 그 토큰은 다음 요청부터 거부된다`() {
        val session = MockHttpSession()
        login(session).andExpect(status().isOk)
        val access = obtainToken(session)["access_token"]
        mvc.perform(get("/kit/perm/me/").header("Authorization", "Bearer $access")).andExpect(status().isOk)
        grants.revoke("test", userId = "kim")
        mvc.perform(get("/kit/perm/me/").header("Authorization", "Bearer $access")).andExpect(status().isUnauthorized).andExpect(jsonPath("$.error").value("invalid_token"))
        val rejected = jdbc.queryForObject("SELECT COUNT(*) FROM kit_audit_event WHERE action = 'auth.token.rejected'", Long::class.java)!!
        assertTrue(rejected >= 1)
    }

    @Test
    fun `서버 메타데이터와 공개키가 열려 있다`() {
        mvc.perform(get("/.well-known/oauth-authorization-server")).andExpect(status().isOk).andExpect(jsonPath("$.issuer").value("https://api.academy.test"))
            .andExpect(jsonPath("$.code_challenge_methods_supported[0]").value("S256"))
        mvc.perform(get("/oauth/jwks.json")).andExpect(status().isOk).andExpect(jsonPath("$.keys.length()").value(2))
    }

    @Test
    fun `TOTP 를 켠 원장은 비밀번호 뒤에 코드를 낸다`() {
        val session = MockHttpSession()
        login(session).andExpect(status().isOk)
        val setup = mvc.perform(csrf(post("/kit/auth/totp/")).session(session)).andExpect(status().isCreated).andReturn()
        val secret = mapper.readTree(setup.response.contentAsString).get("secret").asString()
        val now = kr.co.sandcorp.kit.core.clock.KitClock.now().epochSecond
        val code = kr.co.sandcorp.kit.auth.Totp.code(kr.co.sandcorp.kit.auth.Totp.fromBase32(secret), now)
        mvc.perform(csrf(post("/kit/auth/totp/confirm/")).session(session).contentType(MediaType.APPLICATION_JSON).content("""{"code":"$code"}""")).andExpect(status().isNoContent)
        val next = MockHttpSession()
        login(next).andExpect(status().isOk).andExpect(jsonPath("$.status").value("totp_required"))
        mvc.perform(get("/kit/auth/session/").session(next)).andExpect(status().isUnauthorized)
    }
}
