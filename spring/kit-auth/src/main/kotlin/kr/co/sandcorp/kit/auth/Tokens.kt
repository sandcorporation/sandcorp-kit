package kr.co.sandcorp.kit.auth

import kr.co.sandcorp.kit.core.clock.KitClock
import kr.co.sandcorp.kit.core.errors.KitConfigError
import kr.co.sandcorp.kit.core.scopes.Scopes

private fun normalizeTyp(typ: String): String = typ.lowercase().removePrefix("application/")

/** 401 `invalid_token`. [reason] 은 보안 기록용 짧은 이름(토큰 값을 담지 않는다). */
class TokenRejected(val reason: String) : RuntimeException(reason)

const val ACCESS_TOKEN_TYP = "at+jwt"
const val EXP_LEEWAY_SECONDS = 30L
private val REQUIRED_CLAIMS = listOf("iss", "sub", "aud", "exp", "iat", "jti", "client_id")

/**
 * 받는 외부 issuer(`TRUSTED_ISSUERS` 한 줄). [keySource] 가 있으면 키트 자신의 인가 서버 — JWKS 를 HTTP 로 받지 않고 키 표에서 바로 읽는다(회수 유예 0).
 * [typs] 는 받는 `typ` 값(비면 `typ` 헤더를 보지 않는다 — RFC 9068 을 따르지 않는 IdP). [checkNbf] 가 거짓이면 `nbf` 를 보지 않는다.
 */
class TrustedIssuer(
    val iss: String,
    val jwksUri: String,
    val audience: String,
    val tenantClaim: String = "tenant",
    val algorithms: List<String> = listOf("EdDSA", "RS256"),
    val typs: List<String> = listOf(ACCESS_TOKEN_TYP),
    val checkNbf: Boolean = true,
    val scopeMap: Map<String, List<String>> = emptyMap(),
    val keySource: ((String) -> JwkKey?)? = null,
) {
    val local: Boolean get() = keySource != null

    private val typSet: Set<String> = typs.map(::normalizeTyp).toSet()

    /** `typ` 을 보는가 — 허용 값이 없거나 빈 문자열이 있으면 보지 않는다(RFC 9068 을 따르지 않는 IdP 의 마지막 수단). */
    val checksTyp: Boolean get() = typSet.isNotEmpty() && "" !in typSet

    /** 헤더 `typ`(없으면 거부)이 허용 값 중 하나인가 — 대소문자를 무시하고 `application/` 접두를 뗀 꼴로 견준다. */
    fun typAllowed(typ: Any?): Boolean = typ is String && normalizeTyp(typ) in typSet

    init {
        for ((key, values) in scopeMap) {
            if (key.isEmpty() || key.split(' ', '\t', '\n').size != 1) throw KitConfigError("scope_map 키는 공백 없는 문자열이어야 한다: '$key'")
            val bad = values.filter { !Scopes.isPattern(it) }
            if (values.isEmpty() || bad.isNotEmpty()) throw KitConfigError("scope_map['$key'] 는 스코프 패턴이어야 한다: $bad")
        }
    }

    /** `scope_map` 을 한 번 적용한 실효 스코프. 매핑 없는 스코프는 그대로 둔다. */
    fun effectiveScopes(raw: Set<String>): Set<String> =
        if (scopeMap.isEmpty()) raw else raw.flatMap { scopeMap[it] ?: listOf(it) }.toSet()
}

class AccessToken(
    val issuer: TrustedIssuer,
    val sub: String,
    val clientId: String,
    /** `scope_map` 매핑이 끝난 실효 스코프. 발급자가 준 원본은 [rawScopes]. */
    val scopes: Set<String>,
    val rawScopes: Set<String>,
    val jti: String,
    val iat: Long,
    val exp: Long,
    val kid: String,
    val tenant: String?,
    val claims: Map<String, Any?>,
) {
    /** 사람 없는 클라이언트 토큰(`client_credentials`, RFC 9068 `sub` = `client_id`). */
    val isClient: Boolean get() = sub == clientId
}

typealias TokenCheck = (AccessToken) -> Unit

/** 액세스 토큰 검증 — authkit T1–T10. 순서는 `spec/modules/auth.md` 「토큰 검증」. */
class AccessTokenValidator(
    private val issuers: () -> List<TrustedIssuer>,
    private val gate: AuthGate,
    checks: List<TokenCheck> = emptyList(),
) {
    private val caches = JwksCaches(gate)
    private val checks = java.util.concurrent.CopyOnWriteArrayList(checks)

    fun register(check: TokenCheck) {
        checks += check
    }

    private fun isInt(v: Any?) = v is Int || v is Long || v is java.math.BigInteger

    private fun long(v: Any?): Long = (v as Number).toLong()

    /** 검증한 토큰 또는 [TokenRejected]. [audience] 를 주면 issuer 설정의 값 대신 그것과 비교한다(MCP 처럼 자원마다 `aud` 가 다를 때). */
    fun validate(token: String, audience: String? = null): AccessToken {
        val jwt = try {
            Jwt.parse(token)
        } catch (_: MalformedJwt) {
            throw TokenRejected("malformed")
        }
        val issuer = issuers().firstOrNull { it.iss == jwt.claims["iss"] } ?: throw TokenRejected("untrusted_issuer")
        val typ = jwt.header["typ"]
        if (issuer.checksTyp && !issuer.typAllowed(typ)) throw TokenRejected("typ")
        val kid = jwt.header["kid"]
        val alg = jwt.header["alg"]
        if (alg !in issuer.algorithms || kid !is String || alg !is String) throw TokenRejected("alg")
        val key = issuer.keySource?.invoke(kid) ?: if (issuer.keySource != null) null else caches.cache(issuer.jwksUri, issuer.iss).keyFor(kid)
        if (key == null || key.alg != alg) throw TokenRejected("unknown_kid")
        if (!Jwt.verify(jwt, alg, key.key)) throw TokenRejected("signature")
        val claims = jwt.claims
        if (REQUIRED_CLAIMS.any { it !in claims }) throw TokenRejected("claims")
        val sub = claims["sub"]
        val clientId = claims["client_id"]
        val jti = claims["jti"]
        val scope = claims["scope"] ?: ""
        val tenant = claims[issuer.tenantClaim]
        val nbf = claims["nbf"]
        if (!(sub is String && sub.isNotEmpty() && clientId is String && jti is String && scope is String && isInt(claims["iat"]) && isInt(claims["exp"]) &&
                (tenant == null || tenant is String) && (!issuer.checkNbf || "nbf" !in claims || isInt(nbf)))
        ) {
            throw TokenRejected("claims")
        }
        if (claims["iss"] != issuer.iss) throw TokenRejected("issuer")
        if (claims["aud"] != (audience ?: issuer.audience)) throw TokenRejected("audience") // 문자열로 정확히 같아야 한다
        val now = KitClock.now().epochSecond
        if (now > long(claims["exp"]) + EXP_LEEWAY_SECONDS) throw TokenRejected("expired")
        if (issuer.checkNbf && nbf != null && now + EXP_LEEWAY_SECONDS < long(nbf)) throw TokenRejected("not_yet_valid")
        val raw = scope.split(' ').filter { it.isNotEmpty() }.toSet()
        val access = AccessToken(issuer, sub, clientId, issuer.effectiveScopes(raw), raw, jti, long(claims["iat"]), long(claims["exp"]), kid, tenant, claims)
        for (check in checks) check(access)
        return access
    }
}
