package kr.co.sandcorp.kit.auth

import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Test
import java.security.KeyPairGenerator
import java.security.interfaces.RSAPublicKey

/** 외부 JWK 집합의 RS256 공개키는 2048비트 이상만 받는다(RFC 7518 §3.3) — 키트가 만드는 키와 같은 하한. */
class JwksKeyLengthTest {
    private fun jwks(bits: Int, kid: String): Map<String, Any?> {
        val pair = KeyPairGenerator.getInstance("RSA").also { it.initialize(bits) }.generateKeyPair()
        val key = pair.public as RSAPublicKey
        fun unsigned(n: java.math.BigInteger) = n.toByteArray().let { if (it.size > 1 && it[0].toInt() == 0) it.copyOfRange(1, it.size) else it }
        return mapOf("kty" to "RSA", "kid" to kid, "n" to Jwt.b64(unsigned(key.modulus)), "e" to Jwt.b64(unsigned(key.publicExponent)))
    }

    @Test
    fun `2048비트 미만 RSA 공개키는 거부하고 2048비트는 받는다`() {
        val keys = Jwt.usableKeys(mapOf("keys" to listOf(jwks(1024, "short"), jwks(2048, "ok"))))
        assertEquals(setOf("ok"), keys.keys)
    }
}
