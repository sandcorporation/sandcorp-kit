package kr.co.sandcorp.kit.spring.boundary

import jakarta.servlet.http.Cookie
import kr.co.sandcorp.kit.auth.testing.MemoryUsers
import org.junit.jupiter.api.BeforeEach
import org.springframework.beans.factory.annotation.Autowired
import org.springframework.boot.test.context.SpringBootTest
import org.springframework.boot.webmvc.test.autoconfigure.AutoConfigureMockMvc
import org.springframework.http.MediaType
import org.springframework.jdbc.core.JdbcTemplate
import org.springframework.mock.web.MockHttpSession
import org.springframework.test.web.servlet.MockMvc
import org.springframework.test.web.servlet.ResultActions
import org.springframework.test.web.servlet.request.MockHttpServletRequestBuilder
import org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post

/** 스타터 HTTP·세션 경계 시험의 공통 틀 — 키트 표는 H2, 사용자 표는 메모리. 모든 모듈 입구를 켠다. */
@SpringBootTest(
    properties = [
        "spring.datasource.url=jdbc:h2:mem:starter_boundary;DB_CLOSE_DELAY=-1",
        "spring.jpa.hibernate.ddl-auto=validate",
        "spring.jpa.open-in-view=false",
        "sandcorp.kit.allow-fake=true",
        "sandcorp.kit.auth.server-secret=boundary-server-secret",
        "sandcorp.kit.auth.key-encryption-key=boundary-key-encryption-key",
        "sandcorp.kit.auth.modes=session,authorization_server",
        "sandcorp.kit.auth.issuer=https://api.boundary.test",
        "sandcorp.kit.auth.resources[0]=https://api.boundary.test/api",
        "sandcorp.kit.auth.protected-paths=/api",
        "sandcorp.kit.auth.reset-url=https://app.boundary.test/reset",
        "sandcorp.kit.mcp.resource=https://api.boundary.test/api",
        "sandcorp.kit.mcp.path=/api/mcp",
        "sandcorp.kit.notify.enabled=true",
        "sandcorp.kit.sheets.enabled=true",
        "sandcorp.kit.ai.enabled=true",
    ],
)
@AutoConfigureMockMvc
abstract class BoundaryHarness {
    @Autowired lateinit var mvc: MockMvc

    @Autowired lateinit var users: MemoryUsers

    @Autowired lateinit var jdbc: JdbcTemplate

    @Autowired lateinit var mails: MutableList<Pair<String, String>>

    @BeforeEach
    fun clean() {
        mails.clear()
        listOf("kit_auth_loginfailure", "kit_auth_passwordresettoken").forEach { jdbc.update("delete from $it") }
    }

    protected fun csrf(builder: MockHttpServletRequestBuilder): MockHttpServletRequestBuilder = builder.cookie(Cookie("csrftoken", "t-1")).header("X-CSRFToken", "t-1")

    protected fun json(builder: MockHttpServletRequestBuilder, body: String): MockHttpServletRequestBuilder = builder.contentType(MediaType.APPLICATION_JSON).content(body)

    protected fun login(session: MockHttpSession, username: String, password: String): ResultActions =
        mvc.perform(json(csrf(post("/kit/auth/login/")).session(session), """{"username":"$username","password":"$password"}"""))
}
