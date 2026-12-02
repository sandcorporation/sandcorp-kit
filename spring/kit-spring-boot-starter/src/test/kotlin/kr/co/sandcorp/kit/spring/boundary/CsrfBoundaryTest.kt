package kr.co.sandcorp.kit.spring.boundary

import kr.co.sandcorp.kit.spring.KitCsrfInterceptor
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.Test
import org.springframework.beans.factory.annotation.Autowired
import org.springframework.mock.web.MockHttpSession
import org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post
import org.springframework.test.web.servlet.request.MockMvcRequestBuilders.request
import org.springframework.test.web.servlet.result.MockMvcResultMatchers.jsonPath
import org.springframework.test.web.servlet.result.MockMvcResultMatchers.status
import org.springframework.http.HttpMethod
import org.springframework.web.servlet.mvc.method.annotation.RequestMappingHandlerMapping

/** 세션 쓰기의 CSRF — 입구마다 다르게 판정하던 것을 한 곳(`KitCsrfInterceptor`)으로 모았다(`spec/modules/auth.md` 「세션 경계」). */
class CsrfBoundaryTest : BoundaryHarness() {
    @Autowired lateinit var mapping: RequestMappingHandlerMapping

    private val unsafe = listOf(HttpMethod.POST, HttpMethod.PUT, HttpMethod.PATCH, HttpMethod.DELETE)

    private fun concrete(pattern: String) = pattern.replace(Regex("\\{[^}]*}"), "1").replace("**", "x").replace("*", "x")

    @Test
    fun `등록된 모든 세션 쓰기 입구는 CSRF 없이는 거부되고 면제는 밝힌 것뿐이다`() {
        val exempt = sortedSetOf<String>()
        var visited = 0
        for ((info, handler) in mapping.handlerMethods) {
            val verbs = info.methodsCondition.methods.map { HttpMethod.valueOf(it.name) }.ifEmpty { unsafe }.filter { it in unsafe }
            val patterns = info.pathPatternsCondition?.patternValues.orEmpty()
            for (pattern in patterns) {
                for (verb in verbs) {
                    val session = MockHttpSession()
                    val result = mvc.perform(request(verb, concrete(pattern)).session(session)).andReturn()
                    if (KitCsrfInterceptor.exempt(handler)) {
                        exempt += "$verb $pattern"
                        assertTrue(result.response.status != 403 || !result.response.contentAsString.contains("csrf_failed"), "면제 표지가 있는 $verb $pattern 이 CSRF 로 막혔다")
                    } else {
                        assertEquals(403, result.response.status, "CSRF 없는 $verb $pattern 이 거부되지 않았다 (${result.response.status})")
                        assertTrue(result.response.contentAsString.contains("csrf_failed"), "$verb $pattern: ${result.response.contentAsString}")
                    }
                    visited++
                }
            }
        }
        assertTrue(visited >= 25, "핸들러 매핑을 충분히 훑었는가: $visited")
        assertEquals(
            listOf(
                "DELETE /api/mcp", "PATCH /api/mcp", "POST /api/mcp", "POST /kit/notify/webhooks/solapi/{endpoint}/", "POST /oauth/revoke", "POST /oauth/token", "POST /oauth/userinfo", "PUT /api/mcp",
            ),
            exempt.toList(),
            "면제는 밝힌 입구뿐이다 — 새 면제는 이 목록과 사유(@CsrfExempt)를 함께 더한다",
        )
    }

    @Test
    fun `앱이 새로 낸 입구도 따로 손대지 않아도 CSRF 를 요구한다`() {
        mvc.perform(post("/api/probe").session(MockHttpSession())).andExpect(status().isForbidden).andExpect(jsonPath("$.error").value("csrf_failed"))
        mvc.perform(csrf(post("/api/probe")).session(MockHttpSession())).andExpect(status().isOk)
    }

    @Test
    fun `보호 경로 밖의 Bearer 헤더는 CSRF 를 면제하지 않는다`() {
        mvc.perform(post("/kit/auth/logout/").header("Authorization", "Bearer 아무-토큰").session(MockHttpSession()))
            .andExpect(status().isForbidden).andExpect(jsonPath("$.error").value("csrf_failed"))
        mvc.perform(post("/kit/perm/roles/").header("Authorization", "Bearer 아무-토큰").session(MockHttpSession()))
            .andExpect(status().isForbidden).andExpect(jsonPath("$.error").value("csrf_failed"))
    }

    @Test
    fun `보호 경로의 Bearer 는 토큰 검증으로 가고 컨텍스트 경로가 있어도 같은 판정이다`() {
        mvc.perform(post("/api/probe").header("Authorization", "Bearer 아무-토큰")).andExpect(status().isUnauthorized)
        mvc.perform(post("/app/api/probe").contextPath("/app").header("Authorization", "Bearer 아무-토큰")).andExpect(status().isUnauthorized)
        mvc.perform(post("/app/kit/auth/logout/").contextPath("/app").header("Authorization", "Bearer 아무-토큰")).andExpect(status().isForbidden).andExpect(jsonPath("$.error").value("csrf_failed"))
    }
}
