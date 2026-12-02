package kr.co.sandcorp.kit.auth

import kr.co.sandcorp.kit.audit.AuditRuntime
import org.slf4j.LoggerFactory
import kr.co.sandcorp.kit.core.errors.NotFound
import kr.co.sandcorp.kit.core.errors.NotPermitted
import java.net.URI

/** 401 `invalid_token`(RFC 6750). 까닭은 보안 기록에만 — 응답에는 없다. [resource] 가 있으면 `WWW-Authenticate` 에 보호 자원 메타데이터 주소를 싣는다. */
class InvalidToken(message: String = "", val resource: String = "") : NotPermitted(message) {
    override val defaultCode: String get() = "invalid_token"
    override val status: Int get() = 401
    override val security: Boolean get() = true

    override fun headers(): Map<String, String> = if (resource.isEmpty()) emptyMap() else mapOf("WWW-Authenticate" to wwwAuthenticate(resource, code))
}

const val WELL_KNOWN_RESOURCE = "/.well-known/oauth-protected-resource"

/** RFC 9728 3.1: 호스트와 경로 사이에 well-known 을 끼운다. */
fun metadataUrl(resource: String): String {
    val uri = URI.create(resource)
    val tail = if (uri.rawPath.isNullOrEmpty() || uri.rawPath == "/") "" else uri.rawPath
    return "${uri.scheme}://${uri.rawAuthority}$WELL_KNOWN_RESOURCE$tail"
}

fun wwwAuthenticate(resource: String, error: String? = null): String =
    "Bearer " + (listOfNotNull(error?.let { "error=\"$it\"" }, "resource_metadata=\"${metadataUrl(resource)}\"")).joinToString(", ")

/** 한 요청이 가져온 토큰의 주인 — 필터가 [kr.co.sandcorp.kit.core.tenancy.Principal] 로 바꾼다. 사람이면 [userId], 클라이언트면 [client]. */
class TokenIdentity(
    val access: AccessToken,
    val userId: String?,
    val client: FederatedClientRow?,
    /** 그 테넌트에서 클라이언트에 배정된 역할 스코프(패턴). */
    val clientScopes: (tenantId: String) -> Set<String>,
)

/**
 * Bearer 경계(`spec/modules/auth.md` 「주체」) — 서블릿을 모른다. 보호 경로 판정 → 토큰 검증(경로가 속한 자원이 audience) → 사람·클라이언트 연결.
 * 거부는 [InvalidToken] 이고 보안 기록 `auth.token.rejected`(`meta.reason`)를 남긴다.
 */
/** 거절 사유 훅 — 닫힌 사유 목록(`spec/modules/auth.md` 「주체」). 앱의 `(request, reason)` 훅은 스타터가 이 창구에 잇는다. */
fun interface BearerRejectedHook {
    fun rejected(reason: String)
}

val BEARER_REJECT_REASONS: Set<String> = setOf(
    "malformed", "untrusted_issuer", "typ", "alg", "unknown_kid", "claims", "signature", "issuer", "audience", "expired", "not_yet_valid",
    "unmapped_subject", "inactive_user", "unknown_client", "revoked", "missing", "outside_protected_paths", "unverified",
)

class BearerBoundary(
    private val settings: () -> AuthSettings,
    private val validator: AccessTokenValidator,
    private val issuers: () -> List<TrustedIssuer>,
    private val server: OAuthServer?,
    private val federation: Federation,
    private val users: UserDirectory,
) {
    /** 이 경로에서 Bearer 를 읽는가 — `/oauth/`·`/.well-known/` 은 접두와 무관하게 먼저 뺀다. 설정이 없으면 전 경로. */
    fun applies(path: String): Boolean {
        if (path.startsWith("/oauth/") || path.startsWith("/.well-known/")) return false
        val prefixes = settings().protectedPaths
        return prefixes.isEmpty() || prefixes.any { prefix ->
            val root = prefix.trimEnd('/')
            root.isEmpty() || path == root || path.startsWith("$root/")
        }
    }

    /**
     * 이 요청이 Bearer 로 인증하는 요청인가 — 토큰 값을 돌려준다. 헤더가 없거나 [applies] 가 아닌 경로(보호 경로 밖·`/oauth/`·`/.well-known/`)의 Bearer 는 없는 것과 같아 null.
     * Bearer 필터와 CSRF 확인이 **이 한 함수**로 판정한다 — 두 경계가 달리 판단하지 못한다. [path] 는 컨텍스트 경로를 뺀 앱 안의 경로.
     */
    fun bearerFor(path: String, authorization: String?): String? = bearerToken(authorization)?.takeIf { applies(path) }

    /** 경로가 속한 자기 자원(없으면 issuer 설정의 audience). */
    fun audienceFor(path: String): String? = server?.resourceForPath(path)

    private fun defaultResource() = issuers().firstOrNull()?.audience.orEmpty()

    /** 거절 사유 훅(`ON_BEARER_REJECTED`) — 401 을 내기 직전에 한 번. 응답은 바꾸지 않고, 훅이 던져도 삼킨다(예외 클래스 이름만 로그). */
    @Volatile
    var onRejected: BearerRejectedHook? = null

    /** 훅에 사유를 알린다 — 목록 밖 사유는 `other` 한 값으로 바꿔 넘긴다. */
    fun announce(reason: String) {
        val hook = onRejected ?: return
        try {
            hook.rejected(if (reason in BEARER_REJECT_REASONS) reason else "other")
        } catch (e: Exception) {
            LoggerFactory.getLogger("sandcorp.kit.auth").warn("ON_BEARER_REJECTED 훅 실패: {}", e.javaClass.simpleName) // 문장에 자격 증명이 섞일 수 있어 클래스 이름만
        }
    }

    fun reject(reason: String, resource: String = ""): InvalidToken {
        val error = InvalidToken("토큰을 받을 수 없다", resource.ifEmpty { defaultResource() })
        announce(reason)
        return AuditRuntime.recorder?.refuse(error, "auth.token.rejected", reason) ?: error
    }

    /** 토큰을 검증하고 주인을 찾는다. */
    fun authenticate(token: String, path: String): TokenIdentity {
        val audience = audienceFor(path)
        val access = try {
            validator.validate(token, audience)
        } catch (error: TokenRejected) {
            throw reject(error.reason, audience.orEmpty())
        }
        val resource = audience.orEmpty()
        return try {
            if (access.isClient) {
                val client = federation.clientFor(access)
                TokenIdentity(access, null, client) { tenantId -> federation.clientRoleScopes(client, tenantId) }
            } else if (access.issuer.local) {
                val user = users.byId(access.sub)?.takeIf { it.active } ?: throw TokenRejected("inactive_user")
                TokenIdentity(access, user.id, null) { emptySet() }
            } else {
                TokenIdentity(access, federation.userFor(access).id, null) { emptySet() }
            }
        } catch (error: TokenRejected) {
            throw reject(error.reason, resource)
        }
    }

    /** RFC 9728 보호 자원 메타데이터 — [rest] 는 `/.well-known/oauth-protected-resource` 뒤의 경로. 없는 자원은 404. */
    fun protectedResource(rest: String): Map<String, Any?> {
        val wanted = (if (rest.isEmpty()) "" else "/$rest").trimEnd('/')
        val all = issuers()
        val pairs = all.filter { !it.local }.map { it.audience to it.iss } +
            (all.firstOrNull { it.local }?.let { local -> server?.resources().orEmpty().map { it to local.iss } } ?: emptyList())
        val found = pairs.filter { (uri, _) -> URI.create(uri).rawPath.orEmpty().trimEnd('/') == wanted }
        if (found.isEmpty()) throw NotFound("보호 자원이 없다")
        return linkedMapOf("resource" to found[0].first, "authorization_servers" to found.map { it.second }.toSortedSet().toList(), "bearer_methods_supported" to listOf("header"))
    }

    /** OIDC UserInfo — 키트가 발급한 `openid` 토큰만(자원 하나에 결속돼 있으니 그 `aud` 로 검증). */
    fun userinfo(token: String): Map<String, Any?> {
        val resources = server?.resources().orEmpty()
        val access = try {
            val aud = Jwt.parse(token).claims["aud"]
            if (aud !is String || aud !in resources) throw TokenRejected("audience")
            validator.validate(token, aud)
        } catch (error: TokenRejected) {
            throw reject(error.reason)
        } catch (_: MalformedJwt) {
            throw reject("malformed")
        }
        if (!access.issuer.local || OAuthServer.OPENID !in access.scopes) throw reject("scope")
        return mapOf("sub" to access.sub)
    }

    companion object {
        /** `Authorization: Bearer <값>` 의 값. 아니면 null. */
        fun bearerToken(header: String?): String? {
            val parts = header?.trim()?.split(Regex("\\s+"), limit = 2) ?: return null
            return if (parts.size == 2 && parts[0].equals("Bearer", ignoreCase = true) && parts[1].isNotEmpty()) parts[1] else null
        }
    }
}

