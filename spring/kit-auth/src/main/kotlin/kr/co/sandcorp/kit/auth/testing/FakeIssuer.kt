package kr.co.sandcorp.kit.auth.testing

import kr.co.sandcorp.kit.auth.Jwt
import kr.co.sandcorp.kit.auth.NetworkGate
import kr.co.sandcorp.kit.auth.TrustedIssuer
import kr.co.sandcorp.kit.core.clock.KitClock
import kr.co.sandcorp.kit.core.outbound.Stage
import kr.co.sandcorp.kit.core.outbound.testing.FakeNetwork
import kr.co.sandcorp.kit.core.outbound.testing.FakeReply
import java.net.URI
import java.security.KeyPair
import java.util.UUID

/** 외부 IdP 흉내 — Ed25519 키로 액세스 토큰을 서명하고 `FakeNetwork` 위에서 `jwksUri` 를 내준다. [rotate] 는 키를 바꾸고 [serving] 이 거짓이면 JWKS 연결이 실패한다. */
class FakeIssuer(
    val iss: String,
    val jwksUri: String,
    val audience: String,
    val tenantClaim: String = "tenant",
    val net: FakeNetwork = FakeNetwork(),
) {
    @Volatile
    var serving = true
    private var kid = "k1"
    private var pair: KeyPair = Jwt.newKeyPair("EdDSA")
    private val retired = mutableMapOf<String, KeyPair>()

    init {
        net.addHost(URI.create(jwksUri).host, listOf("93.184.216.34"))
        net.route(jwksUri) { _ ->
            if (!serving) {
                FakeReply(fail = Stage.CONNECT, reason = "refused")
            } else {
                FakeReply(200, mapOf("content-type" to "application/json"), Jwt.MAPPER.writeValueAsBytes(mapOf("keys" to listOf(Jwt.jwk(kid, "EdDSA", pair.public)))))
            }
        }
    }

    val gate get() = NetworkGate(net.network)

    fun trusted(
        scopeMap: Map<String, List<String>> = emptyMap(),
        typs: List<String> = listOf("at+jwt"),
        checkNbf: Boolean = true,
    ) = TrustedIssuer(iss, jwksUri, audience, tenantClaim, scopeMap = scopeMap, typs = typs, checkNbf = checkNbf)

    fun rotate() {
        retired[kid] = pair
        kid = "k" + (retired.size + 1)
        pair = Jwt.newKeyPair("EdDSA")
    }

    val currentKid: String get() = kid

    /** 서명한 토큰. [claims] 의 값이 null 이면 그 클레임을 지운다. */
    fun token(
        sub: String,
        scope: String = "booking.read",
        clientId: String = "app-1",
        tenant: String? = null,
        typ: String? = "at+jwt",
        lifetime: Long = 600,
        claims: Map<String, Any?> = emptyMap(),
        kid: String? = this.kid,
        key: KeyPair? = null,
    ): String {
        val now = KitClock.now().epochSecond
        val base = linkedMapOf<String, Any?>(
            "iss" to iss, "sub" to sub, "aud" to audience, "scope" to scope, "client_id" to clientId,
            "jti" to UUID.randomUUID().toString(), "iat" to now, "exp" to now + lifetime,
        )
        if (tenant != null) base[tenantClaim] = tenant
        for ((k, v) in claims) if (v == null) base.remove(k) else base[k] = v
        return Jwt.sign("EdDSA", kid, typ, (key ?: pair).private, base)
    }
}
