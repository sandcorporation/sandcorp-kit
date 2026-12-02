package kr.co.sandcorp.kit.auth.testing

import kr.co.sandcorp.kit.auth.Jwt
import kr.co.sandcorp.kit.auth.Social
import kr.co.sandcorp.kit.auth.SocialProviders
import kr.co.sandcorp.kit.core.clock.KitClock
import kr.co.sandcorp.kit.core.outbound.Network
import kr.co.sandcorp.kit.core.outbound.Request
import kr.co.sandcorp.kit.core.outbound.Stage
import kr.co.sandcorp.kit.core.outbound.parseOutboundUrl
import kr.co.sandcorp.kit.core.outbound.testing.FakeNetwork
import kr.co.sandcorp.kit.core.outbound.testing.FakeReply
import java.net.URI
import java.net.URLDecoder
import java.nio.file.Files
import java.nio.file.Path
import java.security.KeyPair
import java.security.SecureRandom
import javax.crypto.Mac
import javax.crypto.spec.SecretKeySpec

/**
 * 가짜 구글·카카오·네이버 — 관문 `FakeNetwork` 위의 가짜 서버(`spec/modules/auth.md` 「시험 도구」).
 * 녹화 고정본(`spec/vectors/auth/recorded/<제공자>/`, 공식 문서 예시)을 재생하고 코드 1회·클라이언트·`client_secret`·`redirect_uri`·PKCE 를 검사한다.
 * 구글 ID 토큰은 시험 고정 RSA 키로 서명한다. 제공자 이름은 공인 주소 [FAKE_PUBLIC_IP] 로 풀린다 — 모르는 이름은 해석 실패(실네트워크 없음).
 *
 * 한 번만 쓰는 조작([tamper]) — 다음 응답 하나를 바꾼다: `token_status`, `token_body`(키 → 값, null 은 지움), `id_token`(클레임, null 은 지움),
 * `id_token_alg`(`HS256` 이면 HMAC 으로 서명), `id_token_exp_offset`(초), `userinfo_status`, `userinfo_body`(통째로), `network_down`(참이면 연결 실패).
 */
class FakeProviders(dir: Path, clients: Map<String, Pair<String, String>>, val net: FakeNetwork = FakeNetwork()) {
    private class Grant(val provider: String, val clientId: String, val redirectUri: String, val challenge: String, val nonce: String, val sub: String, val email: String, val name: String)

    private val clients = clients.toMap()
    private val recorded: Map<String, Map<String, Map<String, Any?>>> = mapOf(
        "google" to listOf("token.json", "id_token.json", "jwks.json"), "kakao" to listOf("token.json", "user_me.json"), "naver" to listOf("token.json", "nid_me.json"),
    ).mapValues { (name, files) -> files.filter { Files.exists(dir.resolve(name).resolve(it)) }.associateWith { obj(Files.readAllBytes(dir.resolve(name).resolve(it))) } }
    private val key: KeyPair = TestKeys.rsa()
    private val random = SecureRandom()
    private val codes = mutableMapOf<String, Grant>()
    private val tokens = mutableMapOf<String, Grant>()
    val tamper: MutableMap<String, Any?> = mutableMapOf()

    init {
        for (provider in SocialProviders.PRESETS.values) {
            serve(provider.tokenUrl) { request -> if (down()) FakeReply(fail = Stage.CONNECT, reason = "refused") else if (request.method != "POST") json(405, mapOf("error" to "method_not_allowed")) else token(provider.name, form(request.body)) }
            if (provider.userinfoUrl.isNotEmpty()) {
                serve(provider.userinfoUrl) { request ->
                    if (down()) FakeReply(fail = Stage.CONNECT, reason = "refused")
                    else userinfo(provider.name, request.headers.firstOrNull { it.first.equals("authorization", true) }?.second ?: "")
                }
            }
            if (provider.jwksUri.isNotEmpty()) serve(provider.jwksUri) { _ -> if (down()) FakeReply(fail = Stage.CONNECT, reason = "refused") else json(200, jwks()) }
        }
    }

    val network: Network get() = net.network

    val calls: List<Request> get() = net.calls

    fun jwks(): Map<String, Any?> = mapOf("keys" to listOf(Jwt.jwk(TestKeys.RSA_KID, "RS256", key.public)))

    // --- 사람 쪽(브라우저) ---

    /** authorize 주소를 받아 콜백 질의(`code`·`state` 또는 `error`)를 돌려준다. */
    fun authorize(url: String, sub: String, email: String = "", name: String = "", deny: Boolean = false): MutableMap<String, String> {
        val provider = SocialProviders.PRESETS.values.first { url.startsWith(it.authorizeUrl + "?") }
        val query = form(URI.create(url).rawQuery.toByteArray())
        val state = query["state"] ?: ""
        if (query["client_id"] != clients.getValue(provider.name).first || query["response_type"] != "code") return mutableMapOf("error" to "invalid_request", "state" to state)
        val challenge = query["code_challenge"] ?: ""
        if (provider.caps.pkce && (challenge.isEmpty() || query["code_challenge_method"] != "S256")) return mutableMapOf("error" to "invalid_request", "state" to state)
        if (deny) return mutableMapOf("error" to "access_denied", "state" to state)
        val code = randomToken(16)
        codes[code] = Grant(provider.name, query["client_id"]!!, query["redirect_uri"] ?: "", challenge, query["nonce"] ?: "", sub, email, name)
        return mutableMapOf("code" to code, "state" to state)
    }

    fun forgetCodes() = codes.clear()

    // --- 서버 쪽(FakeNetwork 경로) ---

    private fun serve(url: String, handler: (Request) -> FakeReply) {
        net.addHost(parseOutboundUrl(url).host, listOf(FAKE_PUBLIC_IP))
        net.route(url, handler = handler)
    }

    private fun down(): Boolean = tamper.remove("network_down") == true

    @Suppress("UNCHECKED_CAST")
    private fun overrides(name: String): Map<String, Any?> = (tamper.remove(name) as Map<String, Any?>?) ?: emptyMap()

    private fun token(provider: String, form: Map<String, String>): FakeReply {
        (tamper.remove("token_status") as? Number)?.toInt()?.let { return json(it, mapOf("error" to "server_error")) }
        val grant = codes.remove(form["code"] ?: "")
        val (clientId, clientSecret) = clients.getValue(provider)
        if (form["client_id"] != clientId || form["client_secret"] != clientSecret) return json(401, mapOf("error" to "invalid_client"))
        if (grant == null || grant.provider != provider) return json(400, mapOf("error" to "invalid_grant"))
        if (form["redirect_uri"] != grant.redirectUri || form["grant_type"] != "authorization_code") return json(400, mapOf("error" to "invalid_grant"))
        if (grant.challenge.isNotEmpty() && Social.codeChallenge(form["code_verifier"] ?: "") != grant.challenge) return json(400, mapOf("error" to "invalid_grant"))
        val body = LinkedHashMap(body(recorded.getValue(provider).getValue("token.json")))
        val access = randomToken(24)
        tokens[access] = grant
        body["access_token"] = access
        if ("refresh_token" in body) body["refresh_token"] = randomToken(24)
        if (SocialProviders.PRESETS.getValue(provider).caps.oidc) body["id_token"] = idToken(grant)
        for ((name, value) in overrides("token_body")) if (value == null) body.remove(name) else body[name] = value
        return json(200, body)
    }

    private fun idToken(grant: Grant): String {
        val claims = LinkedHashMap(recorded.getValue("google").getValue("id_token.json")["claims"] as Map<*, *>).mapKeys { it.key as String }.toMutableMap<String, Any?>()
        val at = KitClock.now().epochSecond
        claims.putAll(
            mapOf(
                "aud" to grant.clientId, "azp" to grant.clientId, "sub" to grant.sub, "email" to grant.email, "name" to grant.name,
                "nonce" to grant.nonce, "iat" to at, "exp" to at + ((tamper.remove("id_token_exp_offset") as Number?)?.toLong() ?: 3600L),
            ),
        )
        for ((name, value) in overrides("id_token")) if (value == null) claims.remove(name) else claims[name] = value
        if (tamper.remove("id_token_alg") == "HS256") {
            val input = Jwt.b64(Jwt.MAPPER.writeValueAsBytes(mapOf("alg" to "HS256", "kid" to TestKeys.RSA_KID))) + "." + Jwt.b64(Jwt.MAPPER.writeValueAsBytes(claims))
            val mac = Mac.getInstance("HmacSHA256").apply { init(SecretKeySpec("x".repeat(32).toByteArray(), "HmacSHA256")) }
            return input + "." + Jwt.b64(mac.doFinal(input.toByteArray()))
        }
        return Jwt.sign("RS256", TestKeys.RSA_KID, "JWT", key.private, claims)
    }

    private fun userinfo(provider: String, authorization: String): FakeReply {
        (tamper.remove("userinfo_status") as? Number)?.toInt()?.let { return json(it, mapOf("msg" to "error")) }
        val grant = tokens[authorization.removePrefix("Bearer ")]
        if (grant == null || grant.provider != provider) return json(401, mapOf("msg" to "this access token does not exist", "code" to -401))
        if ("userinfo_body" in tamper) return json(200, tamper.remove("userinfo_body"))
        val body = deep(body(recorded.getValue(provider).getValue(if (provider == "kakao") "user_me.json" else "nid_me.json")))
        if (provider == "kakao") {
            body["id"] = grant.sub.toLong()
            @Suppress("UNCHECKED_CAST")
            val account = body["kakao_account"] as MutableMap<String, Any?>
            account["email"] = grant.email
            @Suppress("UNCHECKED_CAST")
            (account["profile"] as MutableMap<String, Any?>)["nickname"] = grant.name
        } else {
            @Suppress("UNCHECKED_CAST")
            (body["response"] as MutableMap<String, Any?>).putAll(mapOf("id" to grant.sub, "email" to grant.email, "nickname" to grant.name))
        }
        return json(200, body)
    }

    @Suppress("UNCHECKED_CAST")
    private fun body(file: Map<String, Any?>): Map<String, Any?> = file["body"] as Map<String, Any?>

    @Suppress("UNCHECKED_CAST")
    private fun deep(value: Map<String, Any?>): MutableMap<String, Any?> =
        value.entries.associateTo(LinkedHashMap()) { (k, v) -> k to if (v is Map<*, *>) deep(v as Map<String, Any?>) else v }

    @Suppress("UNCHECKED_CAST")
    private fun obj(bytes: ByteArray): Map<String, Any?> = Jwt.MAPPER.readValue(bytes, Map::class.java) as Map<String, Any?>

    private fun json(status: Int, body: Any?) = FakeReply(status, mapOf("content-type" to "application/json"), Jwt.MAPPER.writeValueAsBytes(body))

    private fun form(bytes: ByteArray): Map<String, String> = String(bytes).split('&').filter { it.isNotEmpty() }.associate {
        val (k, v) = it.split('=', limit = 2).let { p -> p[0] to p.getOrElse(1) { "" } }
        URLDecoder.decode(k, Charsets.UTF_8) to URLDecoder.decode(v, Charsets.UTF_8)
    }

    private fun randomToken(bytes: Int) = ByteArray(bytes).also(random::nextBytes).let { Jwt.b64(it) }

    companion object {
        /** 가짜 제공자·IdP 의 이름이 풀리는 공인 주소(문서용 example.com 대역). */
        const val FAKE_PUBLIC_IP = "93.184.215.14"
    }
}
