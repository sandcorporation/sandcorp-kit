package kr.co.sandcorp.kit.auth

import kr.co.sandcorp.kit.audit.AuditRuntime
import kr.co.sandcorp.kit.core.clock.KitClock
import kr.co.sandcorp.kit.core.errors.KitException
import kr.co.sandcorp.kit.core.errors.NotFound
import kr.co.sandcorp.kit.core.outbound.FormField
import kr.co.sandcorp.kit.core.outbound.Limits
import kr.co.sandcorp.kit.core.outbound.OutboundFailed
import kr.co.sandcorp.kit.core.outbound.OutboundRefused
import kr.co.sandcorp.kit.core.outbound.Payload
import kr.co.sandcorp.kit.core.outbound.Target
import kr.co.sandcorp.kit.core.outbound.Transmitter
import kr.co.sandcorp.kit.core.outbound.parseOutboundUrl
import org.springframework.dao.DuplicateKeyException
import org.springframework.jdbc.core.JdbcTemplate
import org.springframework.transaction.support.TransactionTemplate
import java.net.URLEncoder
import java.security.MessageDigest
import java.security.SecureRandom
import java.time.OffsetDateTime
import java.time.ZoneOffset

class ProviderCaps(val oidc: Boolean, val pkce: Boolean, val nonce: Boolean)

class SocialProfile(val provider: String, val sub: String, val email: String = "", val emailVerified: Boolean = false, val displayName: String = "")

/** 소셜 제공자 프리셋 — 끝점·기능·프로필 해석. 설정(`PROVIDERS`)은 `client_id`·`client_secret`·`redirect_uri` 만 더한다. */
class Provider(
    val name: String,
    val caps: ProviderCaps,
    val authorizeUrl: String,
    val tokenUrl: String,
    val scope: String = "",
    val issuers: List<String> = emptyList(),
    val jwksUri: String = "",
    val idTokenAlg: String = "RS256",
    val userinfoUrl: String = "",
    val parseProfile: ((Map<String, Any?>) -> SocialProfile)? = null,
    /** 토큰 요청에 state 를 함께 보낸다(네이버). */
    val tokenState: Boolean = false,
)

class ProviderConfig(val clientId: String, val clientSecret: String, val redirectUri: String = "")

private fun str(value: Any?): String = value as? String ?: ""

@Suppress("UNCHECKED_CAST")
private fun map(value: Any?): Map<String, Any?> = value as? Map<String, Any?> ?: emptyMap()

/** `GET /v2/user/me` — `id`(회원번호, 정수)가 없으면 [IllegalArgumentException]. */
fun kakaoProfile(body: Map<String, Any?>): SocialProfile {
    val sub = body["id"]
    require(sub is Int || sub is Long) { "id 없음" }
    val account = map(body["kakao_account"])
    val nickname = str(map(account["profile"])["nickname"]).ifEmpty { str(map(body["properties"])["nickname"]) }
    val verified = account["is_email_valid"] == true && account["is_email_verified"] == true
    return SocialProfile("kakao", sub.toString(), str(account["email"]), verified, nickname)
}

/** `GET /v1/nid/me` — `resultcode` 가 `"00"` 이고 `response.id` 가 있어야 한다. 이메일 확인 여부를 주지 않으므로 `email_verified` 는 거짓. */
fun naverProfile(body: Map<String, Any?>): SocialProfile {
    val response = map(body["response"])
    val sub = str(response["id"])
    require(body["resultcode"] == "00" && sub.isNotEmpty()) { "resultcode 또는 response.id 없음" }
    return SocialProfile("naver", sub, str(response["email"]), false, str(response["nickname"]).ifEmpty { str(response["name"]) })
}

object SocialProviders {
    val PRESETS: Map<String, Provider> = listOf(
        Provider(
            "google", ProviderCaps(oidc = true, pkce = true, nonce = true),
            authorizeUrl = "https://accounts.google.com/o/oauth2/v2/auth", tokenUrl = "https://oauth2.googleapis.com/token",
            scope = "openid email profile", issuers = listOf("https://accounts.google.com", "accounts.google.com"),
            jwksUri = "https://www.googleapis.com/oauth2/v3/certs",
        ),
        Provider(
            "kakao", ProviderCaps(oidc = false, pkce = true, nonce = false),
            authorizeUrl = "https://kauth.kakao.com/oauth/authorize", tokenUrl = "https://kauth.kakao.com/oauth/token",
            userinfoUrl = "https://kapi.kakao.com/v2/user/me", parseProfile = ::kakaoProfile,
        ),
        Provider(
            "naver", ProviderCaps(oidc = false, pkce = false, nonce = false),
            authorizeUrl = "https://nid.naver.com/oauth2.0/authorize", tokenUrl = "https://nid.naver.com/oauth2.0/token",
            userinfoUrl = "https://openapi.naver.com/v1/nid/me", parseProfile = ::naverProfile, tokenState = true,
        ),
    ).associateBy { it.name }
}

/** 콜백을 끝까지 검사한 결과. */
class SocialCallback(val profile: SocialProfile, val intent: String, val nextUrl: String)

/** 연결된 외부 신원 한 줄. */
class ExternalIdentityRow(val id: Long, val userId: String, val provider: String, val sub: String, val email: String = "", val displayName: String = "", val linkedAt: OffsetDateTime? = null)

/**
 * 소셜 로그인·외부 신원 연결(`spec/modules/auth.md` 「소셜 로그인」).
 * 흐름: [start](시도를 세션에 두고 authorize 주소) → 제공자 → [finish](콜백 검사 → 토큰 교환 → ID 토큰 또는 프로필 API) → [signIn] 또는 [link].
 * 바깥 호출은 제공자마다 관문 `configured` 전송기 하나 — `client_secret` 은 토큰 요청에만 폼 칸으로, 액세스 토큰은 사용자 정보 끝점에만 bearer 로.
 */
class Social(
    private val jdbc: JdbcTemplate,
    private val tx: TransactionTemplate,
    private val gate: AuthGate,
    private val jwks: JwksCaches,
    private val login: SessionLogin,
    private val users: UserDirectory,
    private val providers: () -> Map<String, ProviderConfig>,
    /** 가입 정책 `ON_FIRST_SOCIAL_LOGIN(profile) -> userId?` — 없거나 null 이면 거부(자동 병합 없음). */
    private val firstLogin: ((SocialProfile) -> String?)? = null,
    private val random: SecureRandom = SecureRandom(),
) {
    private class Client(val provider: Provider, val clientId: String, val clientSecret: String, val redirectUri: String)

    private fun now() = KitClock.now()

    private fun client(name: String, redirectBase: String): Client {
        val preset = SocialProviders.PRESETS[name]
        val config = providers()[name]
        if (preset == null || config == null) throw UnknownProvider("소셜 제공자 '$name' 가 설정에 없다")
        val redirect = config.redirectUri.ifEmpty { "${redirectBase.trimEnd('/')}/kit/auth/social/$name/callback/" }
        return Client(preset, config.clientId, config.clientSecret, redirect)
    }

    private fun <E : KitException> refuse(error: E, action: String, reason: String, meta: Map<String, Any?>): E =
        AuditRuntime.recorder?.refuse(error, action, reason, meta = meta) ?: error

    private fun reject(reason: String, provider: String) =
        refuse(SocialLoginFailed("소셜 로그인에 실패했다", reason), "auth.login.failed", "social_$reason", mapOf("provider" to provider))

    private fun token(bytes: Int): String = ByteArray(bytes).also(random::nextBytes).let { Jwt.b64(it) }

    private fun transmitter(client: Client): Transmitter {
        val provider = client.provider
        val token = parseOutboundUrl(provider.tokenUrl)
        val origins = mutableSetOf(token.origin)
        val bearerTo = mutableListOf<Target>()
        if (provider.userinfoUrl.isNotEmpty()) {
            val userinfo = parseOutboundUrl(provider.userinfoUrl)
            origins += userinfo.origin
            bearerTo += Target(userinfo.origin, "GET", userinfo.path)
        }
        val secret = FormField("client_secret", client.clientSecret, listOf(Target(token.origin, "POST", token.path)))
        return gate.configured("auth.social/${provider.name}", origins, Limits.API, listOf(secret), bearerTo)
    }

    // --- 시작 ---

    /**
     * 새 state(·PKCE·nonce)를 세션에 두고 제공자 authorize 주소를 돌려준다. 연결(`link`)은 로그인과 최근 인증이 먼저다.
     * 새 시도는 옛 시도를 지운다. [redirectBase] 는 설정에 `redirect_uri` 가 없을 때 콜백 주소를 만드는 서버 주소.
     */
    fun start(session: AuthSession, name: String, intent: String = "login", nextUrl: String = "", redirectBase: String = ""): String {
        val client = client(name, redirectBase)
        if (client.clientId.isEmpty() || client.clientSecret.isEmpty()) throw reject("config", name)
        if (intent == "link") login.requireRecentAuth(session)
        val caps = client.provider.caps
        val attempt = mapOf(
            "provider" to name, "intent" to intent, "next" to nextUrl, "state" to token(32),
            "verifier" to if (caps.pkce) token(64) else "", "nonce" to if (caps.nonce) token(32) else "",
            "started_at" to now().epochSecond,
        )
        session[ATTEMPT] = attempt
        val query = linkedMapOf("response_type" to "code", "client_id" to client.clientId, "redirect_uri" to client.redirectUri, "state" to attempt["state"] as String)
        if (client.provider.scope.isNotEmpty()) query["scope"] = client.provider.scope
        if (caps.pkce) {
            query["code_challenge"] = codeChallenge(attempt["verifier"] as String)
            query["code_challenge_method"] = "S256"
        }
        if (caps.nonce) query["nonce"] = attempt["nonce"] as String
        return client.provider.authorizeUrl + "?" + query.entries.joinToString("&") { "${enc(it.key)}=${enc(it.value)}" }
    }

    private fun enc(value: String) = URLEncoder.encode(value, Charsets.UTF_8)

    // --- 콜백 ---

    /**
     * 콜백을 끝까지 검사한다. 순서: 시도를 꺼낸다(뒤가 실패해도 사라진다) → 제공자·state(상수 시간) → 600초 → `error` → `code`
     * → 토큰 교환 → ID 토큰(OIDC) 또는 프로필 API.
     */
    fun finish(session: AuthSession, name: String, query: Map<String, String>, redirectBase: String = ""): SocialCallback {
        val client = client(name, redirectBase)
        val attempt = map(session.remove(ATTEMPT))
        val state = str(attempt["state"])
        if (attempt["provider"] != name || state.isEmpty() || !constantEq(query["state"] ?: "", state)) throw reject("state", name)
        val started = attempt["started_at"] as? Long ?: (attempt["started_at"] as? Int)?.toLong()
        if (started == null || now().epochSecond > started + ATTEMPT_MAX_AGE_SECONDS) throw reject("expired", name)
        if (!query["error"].isNullOrEmpty()) throw reject("denied", name)
        val code = query["code"]
        if (code.isNullOrEmpty()) throw reject("exchange", name)
        val transmitter = transmitter(client)
        val tokens = exchange(client, transmitter, code, str(attempt["verifier"]), state)
        val profile = if (client.provider.caps.oidc) verifyIdToken(client, tokens, str(attempt["nonce"])) else fetchProfile(client, transmitter, tokens.access)
        return SocialCallback(profile, if (attempt["intent"] == "link") "link" else "login", str(attempt["next"]))
    }

    private class Tokens(val access: String, val idToken: String?)

    private fun exchange(client: Client, transmitter: Transmitter, code: String, verifier: String, state: String): Tokens {
        val form = linkedMapOf("grant_type" to "authorization_code", "code" to code, "redirect_uri" to client.redirectUri, "client_id" to client.clientId)
        if (client.provider.caps.pkce) form["code_verifier"] = verifier
        if (client.provider.tokenState) form["state"] = state
        val payload = try {
            readJsonObject(transmitter.fetch(client.provider.tokenUrl, "POST", mapOf("Accept" to "application/json"), Payload.Form(form)))
        } catch (error: Exception) {
            if (error is OutboundRefused || error is OutboundFailed || error is IllegalStateException || error is tools.jackson.core.JacksonException) throw reject("exchange", client.provider.name)
            throw error
        }
        val access = payload["access_token"]
        val type = payload["token_type"]
        if (access !is String || access.isEmpty()) throw reject("exchange", client.provider.name)
        if (type !is String || !type.equals("bearer", ignoreCase = true)) throw reject("exchange", client.provider.name)
        return Tokens(access, payload["id_token"] as? String)
    }

    /** OIDC Core 3.1.3.7: 알고리즘·`kid` → JWKS 키로 서명 → `iss` 허용 목록 → `aud` 가 정확히 `client_id`(목록이면 `azp` 도) → `exp`(30초 여유) → `nonce`(상수 시간). */
    private fun verifyIdToken(client: Client, tokens: Tokens, nonce: String): SocialProfile {
        val provider = client.provider
        val idToken = tokens.idToken ?: throw reject("token", provider.name)
        val parsed = try {
            Jwt.parse(idToken)
        } catch (_: MalformedJwt) {
            throw reject("token", provider.name)
        }
        val kid = parsed.header["kid"] as? String
        if (parsed.header["alg"] != provider.idTokenAlg || kid == null) throw reject("token", provider.name)
        val key = jwks.cache(provider.jwksUri, provider.issuers[0]).keyFor(kid)
        if (key == null || key.alg != provider.idTokenAlg || !Jwt.verify(parsed, provider.idTokenAlg, key.key)) throw reject("token", provider.name)
        val claims = parsed.claims
        val required = listOf("iss", "sub", "aud", "exp", "iat") + if (provider.caps.nonce) listOf("nonce") else emptyList()
        if (required.any { it !in claims }) throw reject("token", provider.name)
        val aud = claims["aud"]
        val auds = if (aud is List<*>) aud else listOf(aud)
        val exp = claims["exp"]
        val sub = claims["sub"]
        val azp = claims["azp"]
        val ok = claims["iss"] in provider.issuers &&
            client.clientId in auds && (auds.size == 1 || azp == client.clientId) &&
            ("azp" !in claims || azp == client.clientId) &&
            (exp is Int || exp is Long) && sub is String && sub.isNotEmpty()
        if (!ok) throw reject("token", provider.name)
        if (now().epochSecond > exp.toLong() + EXP_LEEWAY_SECONDS) throw reject("token", provider.name)
        if (provider.caps.nonce && !constantEq(str(claims["nonce"]), nonce)) throw reject("token", provider.name)
        return SocialProfile(provider.name, sub, str(claims["email"]), claims["email_verified"] == true, str(claims["name"]))
    }

    private fun fetchProfile(client: Client, transmitter: Transmitter, accessToken: String): SocialProfile {
        val provider = client.provider
        return try {
            provider.parseProfile!!(readJsonObject(transmitter.fetch(provider.userinfoUrl, headers = mapOf("Accept" to "application/json"), bearer = accessToken)))
        } catch (error: Exception) {
            if (error is OutboundRefused || error is OutboundFailed || error is IllegalStateException || error is IllegalArgumentException || error is tools.jackson.core.JacksonException) throw reject("profile", provider.name)
            throw error
        }
    }

    private fun constantEq(a: String, b: String) = MessageDigest.isEqual(a.toByteArray(), b.toByteArray())

    // --- 로그인·연결·해제 ---

    /**
     * 연결된 사용자로 로그인한다(TOTP 가 켜졌으면 그 단계로). 연결이 없으면 가입 정책 `firstLogin(profile)` 에 묻는다 — 기본은 거부.
     * 같은 이메일의 사용자가 있어도 자동으로 합치지 않는다(보안 기록 사유 `same_email`).
     */
    fun signIn(session: AuthSession, profile: SocialProfile): LoginStep {
        var identity = find(profile.provider, profile.sub)
        if (identity == null) {
            val userId = firstLogin?.invoke(profile)
            if (userId == null) {
                val reason = if (emailTaken(profile)) "same_email" else "not_linked"
                throw refuse(IdentityNotLinked("연결된 계정이 없다"), "auth.login.failed", reason, mapOf("provider" to profile.provider))
            }
            identity = create(userId, profile)
        }
        val user = users.byId(identity.userId)
        if (user == null || !user.active) {
            throw refuse(IdentityNotLinked("연결된 계정이 없다"), "auth.login.failed", "inactive", mapOf("provider" to profile.provider))
        }
        return login.beginLogin(session, user, method = "social:${profile.provider}")
    }

    private fun emailTaken(profile: SocialProfile) = profile.email.isNotEmpty() && users.byEmail(profile.email).isNotEmpty()

    private fun row(rs: java.sql.ResultSet) = ExternalIdentityRow(
        rs.getLong(1), rs.getString(2), rs.getString(3), rs.getString(4), rs.getString(5), rs.getString(6), rs.getObject(7, OffsetDateTime::class.java),
    )

    fun find(provider: String, sub: String): ExternalIdentityRow? = jdbc.query(
        "SELECT id, user_id, provider, provider_sub, email, display_name, linked_at FROM kit_auth_externalidentity WHERE provider = ? AND provider_sub = ?",
        { rs, _ -> row(rs) }, provider, sub,
    ).firstOrNull()

    fun identitiesOf(userId: String): List<ExternalIdentityRow> = jdbc.query(
        "SELECT id, user_id, provider, provider_sub, email, display_name, linked_at FROM kit_auth_externalidentity WHERE user_id = ? ORDER BY id",
        { rs, _ -> row(rs) }, userId,
    )

    private fun create(userId: String, profile: SocialProfile): ExternalIdentityRow {
        try {
            jdbc.update(
                "INSERT INTO kit_auth_externalidentity (user_id, provider, provider_sub, email, email_verified, display_name, linked_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                userId, profile.provider, profile.sub, profile.email.take(254), profile.emailVerified, profile.displayName.take(255), OffsetDateTime.ofInstant(now(), ZoneOffset.UTC),
            )
        } catch (_: DuplicateKeyException) {
            throw IdentityInUse("이 외부 신원은 이미 다른 계정에 연결돼 있다")
        }
        AuditRuntime.recorder?.recordChange("auth.identity.linked", "user", userId, meta = mapOf("provider" to profile.provider), tenantId = null)
        return find(profile.provider, profile.sub)!!
    }

    /** 지금 사용자에 외부 신원을 잇는다(최근 인증). 이미 다른 사용자 것이면 `identity_in_use`. */
    fun link(session: AuthSession, profile: SocialProfile): ExternalIdentityRow {
        val user = login.signedInUser(session)
        login.requireRecentAuth(session)
        val existing = find(profile.provider, profile.sub)
        if (existing != null) {
            if (existing.userId != user.id) {
                throw refuse(IdentityInUse("이 외부 신원은 이미 다른 계정에 연결돼 있다"), "auth.identity.link_refused", "in_use", mapOf("provider" to profile.provider))
            }
            return existing
        }
        return create(user.id, profile)
    }

    /** 외부 신원을 끊는다(최근 인증). 비밀번호가 없는 사용자의 마지막 신원은 `last_identity`, 남의 신원은 404. */
    fun unlink(session: AuthSession, identityId: Long) {
        val user = login.signedInUser(session)
        login.requireRecentAuth(session)
        val provider = tx.execute {
            val identities = jdbc.query("SELECT id, provider FROM kit_auth_externalidentity WHERE user_id = ? ORDER BY id FOR UPDATE", { rs, _ -> rs.getLong(1) to rs.getString(2) }, user.id)
            val target = identities.firstOrNull { it.first == identityId } ?: throw NotFound("외부 신원이 없다")
            if (identities.size == 1 && !users.hasUsablePassword(user.id)) throw LastIdentity("마지막 로그인 수단은 끊지 못한다")
            jdbc.update("DELETE FROM kit_auth_externalidentity WHERE id = ?", identityId)
            target.second
        }
        AuditRuntime.recorder?.recordChange("auth.identity.unlinked", "user", user.id, meta = mapOf("provider" to provider), tenantId = null)
    }

    companion object {
        const val ATTEMPT_MAX_AGE_SECONDS = 600L
        const val EXP_LEEWAY_SECONDS = 30L
        private const val ATTEMPT = "kit_auth.social"

        fun codeChallenge(verifier: String): String = Jwt.b64(MessageDigest.getInstance("SHA-256").digest(verifier.toByteArray(Charsets.US_ASCII)))
    }
}
