package kr.co.sandcorp.kit.spring.boundary

import kr.co.sandcorp.kit.core.ext.KitRuntime
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.BeforeEach
import org.junit.jupiter.api.Test
import org.springframework.mock.web.MockHttpSession
import org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get
import org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post
import org.springframework.test.web.servlet.result.MockMvcResultMatchers.jsonPath
import org.springframework.test.web.servlet.result.MockMvcResultMatchers.status

/** 세션 경계 — 비밀번호가 바뀐 뒤의 옛 세션·비활성 사용자·앱 준비 뒤 봉인(HTTP 로 확인). */
class SessionBoundaryTest : BoundaryHarness() {
    private val password = "비밀번호-kim-1234"
    private lateinit var userId: String
    private var name = ""

    @BeforeEach
    fun seed() {
        name = "kim-${System.nanoTime()}"
        userId = users.add(name, "kim@example.test", password).id
    }

    private fun signedIn(): MockHttpSession = MockHttpSession().also { login(it, name, password).andExpect(status().isOk) }

    private fun who(session: MockHttpSession) = mvc.perform(get("/kit/auth/session/").session(session))

    @Test
    fun `비밀번호를 바꾸면 다른 세션은 401 이고 바꾼 세션은 이어진다`() {
        val current = signedIn()
        val other = signedIn()
        who(other).andExpect(status().isOk)
        mvc.perform(json(csrf(post("/kit/auth/password/")).session(current), """{"password":"새-비밀번호-1234"}""")).andExpect(status().isNoContent)
        who(current).andExpect(status().isOk).andExpect(jsonPath("$.recent_auth").value(true))
        who(other).andExpect(status().isUnauthorized)
        mvc.perform(get("/kit/perm/me").session(other)).andExpect(status().isUnauthorized) // 요청 필터의 세션 사용자도 같은 길
    }

    @Test
    fun `비밀번호 재설정을 마치면 옛 세션은 모두 401 이다`() {
        val old = signedIn()
        mvc.perform(json(csrf(post("/kit/auth/password/reset/")), """{"email":"kim@example.test"}""")).andExpect(status().isAccepted)
        val token = mails.single().second.substringAfter("?token=")
        mvc.perform(json(csrf(post("/kit/auth/password/reset/confirm/")), """{"token":"$token","password":"재설정-비밀번호-1234"}""")).andExpect(status().isNoContent)
        who(old).andExpect(status().isUnauthorized)
        login(MockHttpSession(), name, "재설정-비밀번호-1234").andExpect(status().isOk)
    }

    @Test
    fun `비활성화된 사용자의 세션은 401 이다`() {
        val session = signedIn()
        who(session).andExpect(status().isOk)
        users.deactivate(userId)
        who(session).andExpect(status().isUnauthorized)
        mvc.perform(get("/kit/perm/me").session(session)).andExpect(status().isUnauthorized)
    }

    @Test
    fun `앱이 준비되면 확장 상태가 봉인되어 있다`() {
        assertTrue(KitRuntime.sealed(), "스타터가 앱 준비 완료 때 KitRuntime.seal() 을 부른다")
    }
}
