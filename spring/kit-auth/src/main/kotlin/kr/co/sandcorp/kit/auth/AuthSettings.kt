package kr.co.sandcorp.kit.auth

/** 인증 설정(`spec/modules/auth.md` 「설정」). 다른 모듈은 이 객체 하나로 읽는다. */
data class AuthSettings(
    val modes: Set<String> = setOf(SESSION),
    val issuer: String = "",
    val resources: List<String> = emptyList(),
    val scopes: List<String> = emptyList(),
    val trustedIssuers: List<TrustedIssuer> = emptyList(),
    val protectedPaths: List<String> = emptyList(),
    val cimd: Boolean = false,
    val cimdScopes: List<String> = emptyList(),
    val cimdMaxClients: Int = 1000,
    val cimdAllow: List<String>? = null,
    val lockFailures: Int = 5,
    val lockWindow: Long = 900,
    val recentAuth: Long = 600,
    val totpPendingTtl: Long = 300,
    val resetTtl: Long = 1800,
    val loginIdInAudit: String = "raw",
    val totpIssuer: String = "",
    val resetUrl: String = "",
    val loginUrl: String = "/kit/auth/login/",
) {
    val authorizationServer: Boolean get() = AUTHORIZATION_SERVER in modes
    val resourceServer: Boolean get() = RESOURCE_SERVER in modes
    val session: Boolean get() = SESSION in modes

    companion object {
        const val SESSION = "session"
        const val AUTHORIZATION_SERVER = "authorization_server"
        const val RESOURCE_SERVER = "resource_server"
    }
}

/** 키트가 로그인 사용자를 아는 만큼 — 사용자 표는 고객 앱의 것이라 이 창구로만 본다. */
interface AuthUsers {
    fun isActive(userId: String): Boolean
}

/** 인가 서버가 본 테넌트(`tenant` 클레임은 [slug]). */
class AuthTenant(val id: String, val slug: String)
