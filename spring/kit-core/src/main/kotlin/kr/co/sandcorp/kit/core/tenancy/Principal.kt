package kr.co.sandcorp.kit.core.tenancy

enum class PrincipalKind(val wire: String) {
    USER("user"), CLIENT("client"), AI("ai"), SYSTEM("system"), JOB("job");

    companion object {
        fun of(wire: String): PrincipalKind = entries.first { it.wire == wire }
    }
}

enum class Via(val wire: String) {
    WEB("web"), API("api"), MCP("mcp"), AI("ai"), JOB("job"), IMPORT("import"), CLI("cli"), MIGRATION("migration");

    companion object {
        fun of(wire: String): Via = entries.first { it.wire == wire }
    }
}

/** 세션 로그인 주체의 발급자. 토큰 주체는 발급자 URL 을 쓴다. */
const val SESSION_ISSUER = "kit:session"

/**
 * 모든 서비스 함수의 첫 인자(spec/modules/core.md 「Principal」). 사람의 동일성 판단(자기 승인·자기 역할 등)은 [sub] 가 아니라
 * [userId] 로 한다 — 세션·OAuth 토큰·MCP 어느 경로든 같은 사람은 같은 `userId`.
 */
data class Principal(
    val iss: String,
    val sub: String,
    val kind: PrincipalKind,
    val via: Via,
    val userId: String? = null,
    val clientId: String? = null,
    val tenantId: String? = null,
    val membershipId: Long? = null,
    val scopes: Set<String> = emptySet(),
    val display: String = "",
) {
    companion object {
        /** 관리 명령·마이그레이션·시험의 `system` 주체. */
        fun system(via: Via = Via.CLI, name: String = "kit", tenantId: String? = null, scopes: Set<String> = setOf("*")): Principal =
            Principal("kit:system", name, PrincipalKind.SYSTEM, via, tenantId = tenantId, scopes = scopes, display = name)
    }
}
