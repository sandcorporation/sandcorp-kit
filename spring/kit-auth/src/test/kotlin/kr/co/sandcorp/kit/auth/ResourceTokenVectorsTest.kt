package kr.co.sandcorp.kit.auth

import kr.co.sandcorp.kit.auth.testing.FakeIssuer
import kr.co.sandcorp.kit.conformance.Vectors
import kr.co.sandcorp.kit.core.clock.KitClock
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.TestFactory
import java.time.Instant
import java.util.Base64

class ResourceTokenVectorsTest {
    private val vector = Vectors.load("auth/resource-token.json")
    private val fx = vector.fixtures
    private val issuerFx = fx.get("issuer")
    private val tokenFx = fx.get("token")
    private val start = Instant.ofEpochSecond(1772355600)

    @TestFactory
    fun cases() = vector.tests(setOf("claims", "audience", "advance", "typ", "sign", "rotate_after_warmup", "jwks_down_after_warmup", "scope_map", "issuer_config")) { c ->
        KitClock.fixed(start) { clock ->
            val idp = FakeIssuer(issuerFx.get("iss").asString(), issuerFx.get("jwks_uri").asString(), issuerFx.get("audience").asString(), issuerFx.get("tenant_claim").asString())
            @Suppress("UNCHECKED_CAST")
            val scopeMap = (Vectors.plain(c["scope_map"]) as Map<String, Any>?)?.mapValues { (_, v) -> if (v is String) listOf(v) else (v as List<*>).map { it as String } } ?: emptyMap()
            val config = Vectors.plain(c["issuer_config"]) as Map<*, *>? ?: emptyMap<String, Any?>()
            val typs = when (val typ = config["typ"]) {
                null -> listOf("at+jwt")
                is String -> listOf(typ)
                else -> (typ as List<*>).map { it as String }
            }
            val validator = AccessTokenValidator({ listOf(idp.trusted(scopeMap = scopeMap, typs = typs, checkNbf = config["check_nbf"] as Boolean? ?: true)) }, idp.gate)
            fun issue(typ: String? = "at+jwt", sign: String? = null, claims: Map<String, Any?> = emptyMap()): String {
                val base = idp.token(
                    sub = tokenFx.get("sub").asString(), scope = tokenFx.get("scope").asString(), clientId = tokenFx.get("client_id").asString(),
                    tenant = tokenFx.get("tenant").asString(), typ = typ, lifetime = tokenFx.get("lifetime").asLong(), claims = claims,
                )
                return when (sign) {
                    null -> base
                    "hs256" -> {
                        val parts = base.split('.')
                        val header = Jwt.b64(Jwt.MAPPER.writeValueAsBytes(mapOf("alg" to "HS256", "typ" to "at+jwt", "kid" to idp.currentKid)))
                        "$header.${parts[1]}.${Jwt.b64(ByteArray(32))}"
                    }
                    "none" -> {
                        val parts = base.split('.')
                        val header = Jwt.b64(Jwt.MAPPER.writeValueAsBytes(mapOf("alg" to "none", "typ" to "at+jwt", "kid" to idp.currentKid)))
                        "$header.${parts[1]}."
                    }
                    "other_key" -> idp.token(
                        sub = tokenFx.get("sub").asString(), scope = tokenFx.get("scope").asString(), clientId = tokenFx.get("client_id").asString(),
                        tenant = tokenFx.get("tenant").asString(), typ = typ, claims = claims, kid = "unknown-kid", key = Jwt.newKeyPair("EdDSA"),
                    )
                    "tamper_payload" -> {
                        val parts = base.split('.')
                        @Suppress("UNCHECKED_CAST")
                        val body = Jwt.MAPPER.readValue(Base64.getUrlDecoder().decode(parts[1]), Map::class.java) as MutableMap<String, Any?>
                        body["sub"] = "admin"
                        "${parts[0]}.${Jwt.b64(Jwt.MAPPER.writeValueAsBytes(body))}.${parts[2]}"
                    }
                    "garbage" -> "not-a-jwt"
                    else -> error("모르는 sign $sign")
                }
            }
            validator.validate(issue(typ = typs.firstOrNull { it.isNotEmpty() } ?: "at+jwt")) // 미리 받기(warmup) — 그 issuer 가 받는 typ 으로
            if (c["rotate_after_warmup"]?.asBoolean() == true) idp.rotate()
            if (c["jwks_down_after_warmup"]?.asBoolean() == true) {
                idp.serving = false
                clock.advance(601)
            }
            @Suppress("UNCHECKED_CAST")
            val claims = (Vectors.plain(c["claims"]) as Map<String, Any?>?) ?: emptyMap()
            val typ = if (c.has("typ")) c["typ"]!!.let { if (it.isNull) null else it.asString() } else "at+jwt"
            val token = issue(typ, c["sign"]?.asString(), claims)
            clock.advance(c["advance"]?.asLong() ?: 0)
            val expect = c.expect
            try {
                val access = validator.validate(token, c["audience"]?.asString())
                assertTrue(expect.get("accepted").asBoolean(), "받으면 안 된다")
                val scopes = expect.get("scopes")?.toList()?.map { it.asString() }?.toSet() ?: setOf("booking.read")
                val raw = expect.get("raw_scopes")?.toList()?.map { it.asString() }?.toSet() ?: setOf("booking.read")
                assertEquals(scopes, access.scopes)
                assertEquals(raw, access.rawScopes)
            } catch (error: TokenRejected) {
                assertTrue(!expect.get("accepted").asBoolean(), "받아야 한다: ${error.reason}")
                assertEquals(expect.get("reason").asString(), error.reason)
            }
        }
    }
}
