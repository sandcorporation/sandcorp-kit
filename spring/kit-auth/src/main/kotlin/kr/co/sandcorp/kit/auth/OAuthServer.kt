package kr.co.sandcorp.kit.auth

import kr.co.sandcorp.kit.audit.AuditRuntime
import kr.co.sandcorp.kit.core.clock.KitClock
import org.springframework.jdbc.core.JdbcTemplate
import org.springframework.jdbc.support.GeneratedKeyHolder
import org.springframework.transaction.support.TransactionTemplate
import java.net.URLEncoder
import java.security.MessageDigest
import java.sql.ResultSet
import java.time.Instant
import java.time.OffsetDateTime

typealias Params = Map<String, List<String>>

fun Params.first(name: String): String? = this[name]?.firstOrNull()

class OAuthError(val status: Int, val error: String, val description: String = "") : RuntimeException("$error: $description") {
    fun body(): Map<String, Any?> = linkedMapOf("error" to error, "error_description" to description)
}

sealed interface AuthorizeOutcome {
    /** [location] 으로 302. 오류면 [error] 가 있다(리다이렉트하지 않고 본문으로 답하는 오류는 [Rejected]). */
    class Redirect(val location: String, val error: String? = null) : AuthorizeOutcome

    class Rejected(val status: Int, val error: String, val description: String) : AuthorizeOutcome

    /** 제3자 클라이언트 — 동의 화면이 먼저다. */
    class NeedsConsent(val client: OAuthClientRow, val scopes: List<String>) : AuthorizeOutcome
}

sealed interface TokenOutcome {
    class Issued(val body: Map<String, Any?>) : TokenOutcome

    class Failed(val error: OAuthError) : TokenOutcome
}

/**
 * 인가 서버(`spec/modules/auth.md` 「인가 서버」) — OAuth 2.1 인가 코드 + PKCE(S256 만) + RFC 8707 `resource` + OIDC.
 * 키트 도메인 규칙(resource 결속·grant 판 `gv`·리프레시 회전과 재사용 감지·CIMD·비밀 해시 저장)을 직접 구현한다.
 * HTTP 모양(요청 해석·오류 응답)은 얇은 어댑터가 맡는다.
 */
class OAuthServer(
    private val jdbc: JdbcTemplate,
    private val tx: TransactionTemplate,
    private val secrets: AuthSettingsSecrets,
    val keys: SigningKeys,
    val grants: Grants,
    val clients: Clients,
    private val settings: () -> AuthSettings,
    private val users: AuthUsers,
    private val extraClaims: ((userId: String, client: OAuthClientRow) -> Map<String, Any?>)? = null,
) {
    // --- 설정 ---

    fun issuerUrl(): String = settings().issuer.trimEnd('/')

    fun resources(): List<String> = settings().resources

    /** 요청 경로가 속한 자기 자원(경로 접두가 가장 긴 것). 없으면 null. */
    fun resourceForPath(path: String): String? = resources().mapNotNull { uri ->
        val prefix = java.net.URI(uri).path.trimEnd('/')
        if (path == prefix || path.startsWith("$prefix/")) prefix.length to uri else null
    }.maxByOrNull { it.first }?.second

    /** RFC 8414·OIDC 서버 메타데이터. */
    fun metadata(): Map<String, Any?> {
        val base = issuerUrl()
        return linkedMapOf(
            "issuer" to base,
            "authorization_endpoint" to "$base/oauth/authorize",
            "token_endpoint" to "$base/oauth/token",
            "revocation_endpoint" to "$base/oauth/revoke",
            "userinfo_endpoint" to "$base/oauth/userinfo",
            "jwks_uri" to base + JWKS_PATH,
            "scopes_supported" to (settings().scopes.toSet() + OPENID).sorted(),
            "response_types_supported" to listOf("code"),
            "grant_types_supported" to listOf("authorization_code", "refresh_token"),
            "code_challenge_methods_supported" to listOf("S256"),
            "token_endpoint_auth_methods_supported" to AUTH_METHODS,
            "revocation_endpoint_auth_methods_supported" to AUTH_METHODS,
            "subject_types_supported" to listOf("public"),
            "id_token_signing_alg_values_supported" to listOf("RS256", "EdDSA"),
            "client_id_metadata_document_supported" to settings().cimd,
        )
    }

    /** 키트 자신을 받는 issuer — JWKS 를 HTTP 로 받지 않고 키 표에서 바로 읽는다(회수 유예 0). */
    fun localIssuer(): TrustedIssuer? {
        if (!settings().authorizationServer) return null
        val found = resources()
        return TrustedIssuer(issuerUrl(), issuerUrl() + JWKS_PATH, found.firstOrNull() ?: "", algorithms = listOf("EdDSA"), keySource = keys::publicKey)
    }

    /** 키트가 발급한 토큰의 `gv` 가 현재 판과 같아야 한다. 꺼진 클라이언트도 거부. */
    val gvCheck: TokenCheck = check@{ access ->
        if (!access.issuer.local) return@check
        val gv = access.claims["gv"]
        if (gv !is Int && gv !is Long || access.tenant.isNullOrEmpty() || access.sub.isEmpty()) throw TokenRejected("claims")
        val version = jdbc.query(
            "SELECT g.version FROM kit_auth_grantversion g JOIN kit_auth_oauthclient c ON c.id = g.client_id JOIN kit_core_tenant t ON t.id = g.tenant_id WHERE g.user_id = ? AND c.client_id = ? AND c.active = TRUE AND t.slug = ?",
            { rs, _ -> rs.getLong(1) }, access.sub, access.clientId, access.tenant,
        ).firstOrNull()
        if (version == null || (gv as Number).toLong() != version) throw TokenRejected("revoked")
    }

    private fun now(): Instant = KitClock.now()

    private fun encode(v: String) = URLEncoder.encode(v, Charsets.UTF_8)

    // --- authorize ---

    /**
     * 로그인한 사용자([userId], 로그인 시각 [authTime])의 인가 요청. [decision] 은 동의 화면의 답(허용·거부).
     * 순서: 클라이언트·`redirect_uri`(리다이렉트하지 않는 400) → PKCE → `resource` → 스코프 → 동의.
     */
    fun authorize(params: Params, userId: String, tenant: AuthTenant, authTime: Long, decision: Boolean? = null): AuthorizeOutcome {
        val client = params.first("client_id")?.let { clients.find(it) } ?: return AuthorizeOutcome.Rejected(400, "invalid_client", "unknown client")
        val redirect = params.first("redirect_uri")
        if (redirect == null || redirect !in client.redirectUris) return AuthorizeOutcome.Rejected(400, "invalid_request", "redirect_uri is not registered")
        val state = params.first("state")
        fun fail(error: String, description: String): AuthorizeOutcome {
            val query = buildString {
                append("error=").append(encode(error)).append("&error_description=").append(encode(description))
                if (state != null) append("&state=").append(encode(state))
            }
            return AuthorizeOutcome.Redirect(join(redirect, query), error)
        }
        if (params.first("response_type") != "code") return fail("unsupported_response_type", "response_type must be code")
        if (params.first("code_challenge_method") != "S256" || params.first("code_challenge").isNullOrEmpty()) return fail("invalid_request", "PKCE S256 code_challenge is required")
        val resource = params["resource"].orEmpty()
        if (resource.size != 1 || resource[0] !in resources()) return fail("invalid_target", "exactly one registered resource is required")
        val scope = params.first("scope").orEmpty()
        val requested = scope.split(' ').filter { it.isNotEmpty() }
        if (requested.isEmpty() || !scopesOk(client, requested)) return fail("invalid_scope", "scope is not allowed for this client")
        if (!client.firstParty && !consented(userId, client, tenant, requested)) {
            when (decision) {
                null -> return AuthorizeOutcome.NeedsConsent(client, requested)
                false -> return fail("access_denied", "the user denied the request")
                true -> grantConsent(userId, client, tenant, requested)
            }
        }
        val code = secrets.newSecret()
        tx.executeWithoutResult {
            jdbc.update(
                "INSERT INTO kit_auth_authorizationcode (code_hash, client_id, user_id, tenant_id, redirect_uri, scope, resource, nonce, code_challenge, auth_time, grant_version, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                secrets.hash("code:$code"), client.id, userId, tenant.id, redirect, scope, resource[0], (params.first("nonce") ?: "").take(255),
                params.first("code_challenge"), authTime, grants.current(userId, client.id, tenant.id), at(now().plusSeconds(CODE_TTL)),
            )
        }
        val query = "code=" + encode(code) + (if (state != null) "&state=" + encode(state) else "")
        return AuthorizeOutcome.Redirect(join(redirect, query))
    }

    private fun join(redirect: String, query: String) = redirect + (if ('?' in redirect) "&" else "?") + query

    private fun scopesOk(client: OAuthClientRow, requested: List<String>): Boolean {
        val allowed = client.allowedScopes.toSet() + OPENID
        return requested.all { it in allowed }
    }

    // --- 동의 ---

    private fun consented(userId: String, client: OAuthClientRow, tenant: AuthTenant, requested: List<String>): Boolean {
        val scopes = jdbc.query(
            "SELECT scopes FROM kit_auth_consent WHERE user_id = ? AND client_id = ? AND tenant_id = ? AND revoked_at IS NULL",
            { rs, _ -> jsonList(rs.getString(1)) }, userId, client.id, tenant.id,
        ).firstOrNull() ?: return false
        return scopes.containsAll(requested)
    }

    fun grantConsent(userId: String, client: OAuthClientRow, tenant: AuthTenant, requested: List<String>) {
        tx.executeWithoutResult {
            val existing = jdbc.query(
                "SELECT id, scopes, revoked_at FROM kit_auth_consent WHERE user_id = ? AND client_id = ? AND tenant_id = ? FOR UPDATE",
                { rs, _ -> Triple(rs.getLong(1), jsonList(rs.getString(2)), rs.getObject(3) != null) }, userId, client.id, tenant.id,
            ).firstOrNull()
            val before = if (existing == null || existing.third) emptyList() else existing.second
            val after = (kr.co.sandcorp.kit.core.scopes.Scopes.normalize((before + requested).toSet() - OPENID).toSortedSet() + OPENID).toList()
            val json = Jwt.MAPPER.writeValueAsString(after)
            val id = if (existing == null) {
                insertReturningId("INSERT INTO kit_auth_consent (user_id, client_id, tenant_id, scopes, granted_at) VALUES (?, ?, ?, ?, ?)", userId, client.id, tenant.id, json, at(now()))
            } else {
                jdbc.update("UPDATE kit_auth_consent SET scopes = ?, granted_at = ?, revoked_at = NULL WHERE id = ?", json, at(now()), existing.first)
                existing.first
            }
            AuditRuntime.recorder?.recordChange(
                "auth.consent.granted", "kit_auth.consent", id, mapOf("scopes" to (before to after)), mapOf("client_id" to client.clientId), tenant.id,
            )
        }
    }

    class ConsentRow(val id: Long, val clientId: String, val clientName: String, val tenant: String, val scopes: List<String>, val grantedAt: OffsetDateTime)

    /** 로그인한 사람의 살아 있는 동의 목록. */
    fun consents(userId: String): List<ConsentRow> = jdbc.query(
        "SELECT c.id, o.client_id, o.name, t.slug, c.scopes, c.granted_at FROM kit_auth_consent c JOIN kit_auth_oauthclient o ON o.id = c.client_id JOIN kit_core_tenant t ON t.id = c.tenant_id WHERE c.user_id = ? AND c.revoked_at IS NULL ORDER BY c.id",
        { rs, _ -> ConsentRow(rs.getLong(1), rs.getString(2), rs.getString(3), rs.getString(4), jsonList(rs.getString(5)), rs.getObject(6, OffsetDateTime::class.java)) }, userId,
    )

    /** 동의 철회 — 그 (사용자, 클라이언트, 테넌트)의 토큰이 다음 요청부터 거부된다. */
    fun revokeConsent(consentId: Long, userId: String): Boolean = tx.execute {
        val row = jdbc.query(
            "SELECT c.client_id, c.tenant_id, o.client_id FROM kit_auth_consent c JOIN kit_auth_oauthclient o ON o.id = c.client_id WHERE c.id = ? AND c.user_id = ? AND c.revoked_at IS NULL FOR UPDATE",
            { rs, _ -> Triple(rs.getLong(1), rs.getString(2), rs.getString(3)) }, consentId, userId,
        ).firstOrNull() ?: return@execute false
        jdbc.update("UPDATE kit_auth_consent SET revoked_at = ? WHERE id = ?", at(now()), consentId)
        grants.revoke("consent_revoked", userId, row.first, row.second)
        AuditRuntime.recorder?.recordChange("auth.consent.revoked", "kit_auth.consent", consentId, meta = mapOf("client_id" to row.third), tenantId = row.second)
        true
    }

    /** 멤버십이 `active` 가 아니게 됨 → (사용자, 테넌트) 회수. */
    fun onMembershipInactive(userId: String, tenantId: String) = grants.revoke("membership", userId, tenantId = tenantId)

    /** 사용자 비활성 → 사용자 회수. */
    fun onUserDeactivated(userId: String) = grants.revoke("user_inactive", userId)

    // --- token ---

    /** 클라이언트 인증이 `Authorization: Basic` 이면 [basic] 에 (id, secret) 으로 넘긴다. 응답은 `Cache-Control: no-store` 로 낸다. */
    fun token(params: Params, basic: Pair<String, String>? = null): TokenOutcome = tx.execute {
        try {
            val client = authenticate(params, basic)
            TokenOutcome.Issued(
                when (params.first("grant_type")) {
                    "authorization_code" -> codeGrant(params, client)
                    "refresh_token" -> refreshGrant(params, client)
                    null -> throw OAuthError(400, "invalid_request", "grant_type is required")
                    else -> throw OAuthError(400, "unsupported_grant_type", "grant_type is not supported")
                },
            )
        } catch (error: OAuthError) {
            TokenOutcome.Failed(error) // 실패 전에 쓴 상태(재사용 감지의 폐기)는 커밋한다
        }
    }

    private fun authenticate(params: Params, basic: Pair<String, String>?): OAuthClientRow {
        val id = basic?.first ?: params.first("client_id") ?: throw OAuthError(401, "invalid_client", "client authentication failed")
        val client = clients.find(id) ?: throw OAuthError(401, "invalid_client", "client authentication failed")
        val secret = basic?.second ?: params.first("client_secret")
        val ok = if (client.isPublic) secret == null else secret != null && clients.checkSecret(client, secret)
        if (!ok) throw OAuthError(401, "invalid_client", "client authentication failed")
        return client
    }

    /** `resource` 는 선택(RFC 8707) — 없으면 authorize 때 묶인 자원을 쓴다. 주면 정확히 하나이고 authorize 때와 같아야 한다(코드·리프레시 모두, 등록 안 된 값도 다른 값이다). */
    private fun checkResource(requested: List<String>?, bound: String) {
        if (requested != null && (requested.size != 1 || requested[0] != bound)) throw OAuthError(400, "invalid_target", "resource does not match the authorization request")
    }

    private class CodeRow(
        val id: Long, val userId: String, val tenantId: String, val redirectUri: String, val scope: String, val resource: String,
        val nonce: String, val challenge: String, val authTime: Long, val grantVersion: Long, val expiresAt: Instant, val used: Boolean,
    )

    private fun codeRow(rs: ResultSet) = CodeRow(
        rs.getLong("id"), rs.getString("user_id"), rs.getString("tenant_id"), rs.getString("redirect_uri"), rs.getString("scope"), rs.getString("resource"),
        rs.getString("nonce"), rs.getString("code_challenge"), rs.getLong("auth_time"), rs.getLong("grant_version"),
        rs.getObject("expires_at", OffsetDateTime::class.java).toInstant(), rs.getObject("used_at") != null,
    )

    private fun codeGrant(p: Params, client: OAuthClientRow): Map<String, Any?> {
        val code = p.first("code") ?: throw OAuthError(400, "invalid_request", "code is required")
        val row = jdbc.query("SELECT * FROM kit_auth_authorizationcode WHERE code_hash = ? AND client_id = ? FOR UPDATE", { rs, _ -> codeRow(rs) }, secrets.hash("code:$code"), client.id).firstOrNull()
            ?: throw OAuthError(400, "invalid_grant", "invalid code")
        if (row.used) { // 코드 재사용: 그 코드로 받은 토큰까지 끊는다(RFC 6749 4.1.2)
            grants.revoke("code_reuse", row.userId, client.id, row.tenantId)
            AuditRuntime.recorder?.recordSecurity("auth.token.reuse_detected", "code_reuse", meta = mapOf("client_id" to client.clientId), tenantId = row.tenantId)
            throw OAuthError(400, "invalid_grant", "invalid code")
        }
        if (!row.expiresAt.isAfter(now())) throw OAuthError(400, "invalid_grant", "code expired")
        if (p.first("redirect_uri") != row.redirectUri) throw OAuthError(400, "invalid_grant", "redirect_uri does not match")
        val verifier = p.first("code_verifier") ?: throw OAuthError(400, "invalid_request", "code_verifier is required")
        if (verifier.length !in 43..128 || !verifier.all { it.isLetterOrDigit() || it in "-._~" }) throw OAuthError(400, "invalid_request", "invalid code_verifier")
        val challenge = Jwt.b64(MessageDigest.getInstance("SHA-256").digest(verifier.toByteArray(Charsets.US_ASCII)))
        if (!MessageDigest.isEqual(challenge.toByteArray(), row.challenge.toByteArray())) throw OAuthError(400, "invalid_grant", "code_verifier does not match")
        checkResource(p["resource"], row.resource)
        if (!users.isActive(row.userId)) throw OAuthError(400, "invalid_grant", "user is inactive")
        val version = grants.lock(row.userId, client.id, row.tenantId)
        if (version != row.grantVersion) throw OAuthError(400, "invalid_grant", "grant was revoked")
        jdbc.update("UPDATE kit_auth_authorizationcode SET used_at = ? WHERE id = ?", at(now()), row.id)
        val family = insertReturningId(
            "INSERT INTO kit_auth_refreshtokenfamily (client_id, user_id, tenant_id, scope, resource, auth_time, created_at, revoke_reason) VALUES (?, ?, ?, ?, ?, ?, ?, '')",
            client.id, row.userId, row.tenantId, row.scope, row.resource, row.authTime, at(now()),
        )
        val body = tokenResponse(row.userId, client, row.tenantId, row.scope, row.resource, version, family)
        if (OPENID in row.scope.split(' ')) body["id_token"] = idToken(row.userId, client, row.nonce.ifEmpty { null }, row.authTime, body["access_token"] as String)
        return body
    }

    private class RefreshRow(val id: Long, val familyId: Long, val usedAt: Instant?, val expiresAt: Instant)

    private class FamilyRow(val clientPk: Long, val userId: String, val tenantId: String, val scope: String, val resource: String, val revoked: Boolean)

    private fun refreshGrant(p: Params, client: OAuthClientRow): Map<String, Any?> {
        val value = p.first("refresh_token") ?: throw OAuthError(400, "invalid_request", "refresh_token is required")
        val token = jdbc.query(
            "SELECT id, family_id, used_at, expires_at FROM kit_auth_refreshtoken WHERE token_hash = ? FOR UPDATE",
            { rs, _ -> RefreshRow(rs.getLong(1), rs.getLong(2), rs.getObject(3, OffsetDateTime::class.java)?.toInstant(), rs.getObject(4, OffsetDateTime::class.java).toInstant()) },
            secrets.hash("refresh:$value"),
        ).firstOrNull() ?: throw OAuthError(400, "invalid_grant", "invalid refresh_token")
        val family = jdbc.query(
            "SELECT client_id, user_id, tenant_id, scope, resource, revoked_at FROM kit_auth_refreshtokenfamily WHERE id = ?",
            { rs, _ -> FamilyRow(rs.getLong(1), rs.getString(2), rs.getString(3), rs.getString(4), rs.getString(5), rs.getObject(6) != null) }, token.familyId,
        ).first()
        if (family.revoked) throw OAuthError(400, "invalid_grant", "invalid refresh_token")
        var replay: String? = null
        if (token.usedAt != null) { // 이미 쓴 토큰을 다시 냈다 — 유예 안의 재시도가 아니면 패밀리 전체 폐기(gv 는 그대로)
            replay = graceReplay(value, token, family, client)
            if (replay == null) {
                jdbc.update("UPDATE kit_auth_refreshtokenfamily SET revoked_at = ?, revoke_reason = 'reuse' WHERE id = ?", at(now()), token.familyId)
                AuditRuntime.recorder?.recordSecurity("auth.token.reuse_detected", "refresh_reuse", meta = mapOf("client_id" to client.clientId, "family" to token.familyId), tenantId = family.tenantId)
                throw OAuthError(400, "invalid_grant", "invalid refresh_token")
            }
        }
        if (!token.expiresAt.isAfter(now()) || family.clientPk != client.id) throw OAuthError(400, "invalid_grant", "invalid refresh_token")
        p.first("scope")?.let { asked ->
            val held = family.scope.split(' ').toSet()
            if (!asked.split(' ').filter { it.isNotEmpty() }.all { it in held }) throw OAuthError(400, "invalid_scope", "scope exceeds the original grant")
        }
        checkResource(p["resource"], family.resource)
        if (!users.isActive(family.userId)) throw OAuthError(400, "invalid_grant", "user is inactive")
        val version = grants.lock(family.userId, client.id, family.tenantId)
        if (replay == null) jdbc.update("UPDATE kit_auth_refreshtoken SET used_at = ? WHERE id = ?", at(now()), token.id)
        return tokenResponse(family.userId, client, family.tenantId, family.scope, family.resource, version, token.familyId, rotatedFrom = value, replay = replay)
    }

    /**
     * 회전 유예(`REFRESH_REUSE_GRACE`) — 회전한 시각부터 유예 초 이내(경계 포함)에 그 패밀리의 클라이언트가 같은 옛 토큰을 다시 냈고 후속 토큰이 아직 쓰이지 않았으면
     * 재사용이 아니라 재시도다. 후속 토큰은 옛 토큰에서 정해지므로 같은 값을 돌려준다(없으면 `null` — 재사용).
     */
    private fun graceReplay(previous: String, token: RefreshRow, family: FamilyRow, client: OAuthClientRow): String? {
        val grace = settings().refreshReuseGrace
        if (grace <= 0 || family.clientPk != client.id || token.usedAt!!.plusSeconds(grace).isBefore(now())) return null
        val successor = secrets.successorRefresh(previous)
        val unused = jdbc.query(
            "SELECT used_at FROM kit_auth_refreshtoken WHERE token_hash = ? AND family_id = ?", { rs, _ -> rs.getObject(1) == null }, secrets.hash("refresh:$successor"), token.familyId,
        ).firstOrNull()
        return if (unused == true) successor else null
    }

    /** [replay] 가 있으면 유예 안의 재전송 — 후속 토큰을 새로 만들지 않고 그 값을 돌려준다. 유예가 켜져 있으면 회전의 후속 토큰은 [rotatedFrom] 에서 정해진다. */
    private fun tokenResponse(
        userId: String, client: OAuthClientRow, tenantId: String, scope: String, resource: String, version: Long, familyId: Long, rotatedFrom: String? = null, replay: String? = null,
    ): MutableMap<String, Any?> {
        val slug = jdbc.queryForObject("SELECT slug FROM kit_core_tenant WHERE id = ?", String::class.java, tenantId)!!
        val refresh = replay ?: if (rotatedFrom != null && settings().refreshReuseGrace > 0) secrets.successorRefresh(rotatedFrom) else secrets.newSecret()
        if (replay == null) {
            jdbc.update(
                "INSERT INTO kit_auth_refreshtoken (family_id, token_hash, expires_at) VALUES (?, ?, ?)",
                familyId, secrets.hash("refresh:$refresh"), at(now().plusSeconds(REFRESH_TTL)),
            )
        }
        return linkedMapOf(
            "token_type" to "Bearer",
            "access_token" to mintAccess(userId, client, slug, scope, resource, version),
            "expires_in" to ACCESS_TTL,
            "scope" to scope,
            "refresh_token" to refresh,
        )
    }

    private fun mintAccess(userId: String, client: OAuthClientRow, tenantSlug: String, scope: String, resource: String, version: Long): String {
        val row = keys.activeKey("EdDSA")
        val issued = now().epochSecond
        val claims = linkedMapOf<String, Any?>(
            "iss" to issuerUrl(), "sub" to userId, "aud" to resource, "scope" to scope, "client_id" to client.clientId, "tenant" to tenantSlug,
            "jti" to secrets.newSecret(16), "iat" to issued, "exp" to issued + ACCESS_TTL, "gv" to version,
        )
        return Jwt.sign("EdDSA", row.kid, ACCESS_TOKEN_TYP, keys.privateKey(row), claims)
    }

    /** ID 토큰(`openid` 를 청했을 때만, 토큰 엔드포인트에서만). `typ` 이 `JWT` 라 API 에서 거부된다. */
    private fun idToken(userId: String, client: OAuthClientRow, nonce: String?, authTime: Long, accessToken: String): String {
        val alg = client.idTokenAlg
        val row = keys.activeKey(alg)
        val issued = now().epochSecond
        val claims = linkedMapOf<String, Any?>()
        extraClaims?.invoke(userId, client)?.let { claims.putAll(it) }
        RESERVED.forEach(claims::remove)
        claims["iss"] = issuerUrl()
        claims["sub"] = userId
        claims["aud"] = client.clientId
        claims["iat"] = issued
        claims["exp"] = issued + ACCESS_TTL
        claims["auth_time"] = authTime
        if (nonce != null) claims["nonce"] = nonce
        if (alg == "RS256") claims["at_hash"] = Jwt.b64(MessageDigest.getInstance("SHA-256").digest(accessToken.toByteArray()).copyOf(16))
        return Jwt.sign(alg, row.kid, "JWT", keys.privateKey(row), claims)
    }

    // --- 회수(RFC 7009) ---

    /** 리프레시 토큰을 내면 그 패밀리를 폐기한다. 모르는 토큰도 성공이다. 클라이언트 인증이 틀리면 [OAuthError]. */
    fun revokeToken(params: Params, basic: Pair<String, String>? = null) {
        tx.executeWithoutResult {
            val client = authenticate(params, basic)
            val value = params.first("token") ?: return@executeWithoutResult
            val family = jdbc.query(
                "SELECT f.id FROM kit_auth_refreshtoken t JOIN kit_auth_refreshtokenfamily f ON f.id = t.family_id WHERE t.token_hash = ? AND f.client_id = ? AND f.revoked_at IS NULL",
                { rs, _ -> rs.getLong(1) }, secrets.hash("refresh:$value"), client.id,
            ).firstOrNull() ?: return@executeWithoutResult
            jdbc.update("UPDATE kit_auth_refreshtokenfamily SET revoked_at = ?, revoke_reason = 'revoked' WHERE id = ?", at(now()), family)
        }
    }

    // --- 도우미 ---

    private fun insertReturningId(sql: String, vararg args: Any?): Long {
        val holder = GeneratedKeyHolder()
        jdbc.update({ con ->
            con.prepareStatement(sql, arrayOf("id")).also { ps -> args.forEachIndexed { i, a -> ps.setObject(i + 1, a) } }
        }, holder)
        return holder.key!!.toLong()
    }

    companion object {
        const val ACCESS_TTL = 600L
        const val REFRESH_TTL = 30L * 24 * 3600
        const val CODE_TTL = 300L
        const val JWKS_PATH = "/oauth/jwks.json"
        val AUTH_METHODS = listOf("client_secret_basic", "client_secret_post", "none")
        const val OPENID = "openid"
        private val RESERVED = listOf("iss", "sub", "aud", "exp", "iat", "nbf", "nonce", "at_hash", "auth_time", "azp")
    }
}

typealias AuthSettingsSecrets = AuthSecrets
