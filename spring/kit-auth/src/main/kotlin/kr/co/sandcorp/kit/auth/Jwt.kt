package kr.co.sandcorp.kit.auth

import tools.jackson.databind.json.JsonMapper
import java.math.BigInteger
import java.security.KeyFactory
import java.security.KeyPair
import java.security.KeyPairGenerator
import java.security.PrivateKey
import java.security.PublicKey
import java.security.Signature
import java.security.interfaces.EdECPublicKey
import java.security.interfaces.RSAPublicKey
import java.security.spec.EdECPoint
import java.security.spec.EdECPublicKeySpec
import java.security.spec.NamedParameterSpec
import java.security.spec.RSAPublicKeySpec
import java.util.Base64

/** 서명용 공개키 — kty·crv 가 알고리즘을 정한다(RSA → RS256, OKP Ed25519 → EdDSA). */
class JwkKey(val kid: String, val alg: String, val key: PublicKey)

class MalformedJwt(message: String = "") : RuntimeException(message)

/** 서명을 풀기 전의 JWT 한 장. */
class ParsedJwt(val header: Map<String, Any?>, val claims: Map<String, Any?>, val signingInput: ByteArray, val signature: ByteArray)

/** JWS 컴팩트 직렬화(JCA 만 쓴다). 알고리즘은 `EdDSA`(Ed25519)·`RS256`. */
object Jwt {
    val MAPPER: JsonMapper = JsonMapper.builder().build()
    private val B64 = Base64.getUrlEncoder().withoutPadding()
    private val B64D = Base64.getUrlDecoder()

    fun b64(bytes: ByteArray): String = B64.encodeToString(bytes)

    fun unb64(text: String): ByteArray = try {
        B64D.decode(text)
    } catch (_: IllegalArgumentException) {
        throw MalformedJwt("base64url 이 아니다")
    }

    @Suppress("UNCHECKED_CAST")
    private fun obj(bytes: ByteArray): Map<String, Any?> = try {
        MAPPER.readValue(bytes, Map::class.java) as Map<String, Any?>
    } catch (_: Exception) {
        throw MalformedJwt("JSON 객체가 아니다")
    }

    fun parse(token: String): ParsedJwt {
        val parts = token.split('.')
        if (parts.size != 3) throw MalformedJwt("세 조각이 아니다")
        return ParsedJwt(obj(unb64(parts[0])), obj(unb64(parts[1])), "${parts[0]}.${parts[1]}".toByteArray(Charsets.US_ASCII), unb64(parts[2]))
    }

    fun sign(alg: String, kid: String?, typ: String?, key: PrivateKey, claims: Map<String, Any?>): String {
        val header = linkedMapOf<String, Any?>("alg" to alg)
        if (typ != null) header["typ"] = typ
        if (kid != null) header["kid"] = kid
        val input = b64(MAPPER.writeValueAsBytes(header)) + "." + b64(MAPPER.writeValueAsBytes(claims))
        val signer = Signature.getInstance(jca(alg)).apply { initSign(key); update(input.toByteArray(Charsets.US_ASCII)) }
        return input + "." + b64(signer.sign())
    }

    fun verify(jwt: ParsedJwt, alg: String, key: PublicKey): Boolean = try {
        Signature.getInstance(jca(alg)).run {
            initVerify(key)
            update(jwt.signingInput)
            verify(jwt.signature)
        }
    } catch (_: Exception) {
        false
    }

    private fun jca(alg: String): String = when (alg) {
        "EdDSA" -> "Ed25519"
        "RS256" -> "SHA256withRSA"
        else -> throw IllegalArgumentException("모르는 알고리즘 $alg")
    }

    fun newKeyPair(alg: String): KeyPair = when (alg) {
        "EdDSA" -> KeyPairGenerator.getInstance("Ed25519").generateKeyPair()
        "RS256" -> KeyPairGenerator.getInstance("RSA").apply { initialize(2048) }.generateKeyPair()
        else -> throw IllegalArgumentException("모르는 알고리즘 $alg")
    }

    // --- JWK ---

    /** 공개키를 JWK 객체로. */
    fun jwk(kid: String, alg: String, key: PublicKey): Map<String, Any?> = when (key) {
        is EdECPublicKey -> {
            val y = key.point.y.toByteArray().reversedArray().copyOf(32) // 리틀엔디언 32바이트
            if (key.point.isXOdd) y[31] = (y[31].toInt() or 0x80).toByte()
            linkedMapOf("kty" to "OKP", "crv" to "Ed25519", "x" to b64(y), "kid" to kid, "use" to "sig", "alg" to alg)
        }
        is RSAPublicKey -> linkedMapOf("kty" to "RSA", "n" to b64(unsigned(key.modulus)), "e" to b64(unsigned(key.publicExponent)), "kid" to kid, "use" to "sig", "alg" to alg)
        else -> throw IllegalArgumentException("지원하지 않는 키")
    }

    private fun unsigned(n: BigInteger): ByteArray = n.toByteArray().let { if (it.size > 1 && it[0].toInt() == 0) it.copyOfRange(1, it.size) else it }

    /** `{"keys": [...]}` 에서 서명용 RSA(RS256)·OKP Ed25519(EdDSA) 키만. 집합이 아니면 [IllegalArgumentException]. */
    fun usableKeys(document: Any?): Map<String, JwkKey> {
        val keys = ((document as? Map<*, *>)?.get("keys") as? List<*>) ?: throw IllegalArgumentException("JWK 집합이 아니다")
        val out = linkedMapOf<String, JwkKey>()
        for (entry in keys) {
            val jwk = entry as? Map<*, *> ?: continue
            val kid = jwk["kid"] as? String ?: continue
            val alg = when {
                jwk["kty"] == "RSA" && jwk["crv"] == null -> "RS256"
                jwk["kty"] == "OKP" && jwk["crv"] == "Ed25519" -> "EdDSA"
                else -> continue
            }
            if ((jwk["alg"] ?: alg) != alg || (jwk["use"] ?: "sig") != "sig") continue
            try {
                out[kid] = JwkKey(kid, alg, if (alg == "RS256") rsa(jwk) else ed(jwk))
            } catch (_: Exception) {
                continue
            }
        }
        return out
    }

    /** RSA 공개키 — 2048비트 미만은 거부한다(RFC 7518 §3.3, 키트가 만드는 키와 같은 하한). */
    private fun rsa(jwk: Map<*, *>): PublicKey {
        val modulus = BigInteger(1, unb64(jwk["n"] as String))
        require(modulus.bitLength() >= MIN_RSA_BITS) { "RSA 키가 너무 짧다" }
        return KeyFactory.getInstance("RSA").generatePublic(RSAPublicKeySpec(modulus, BigInteger(1, unb64(jwk["e"] as String))))
    }

    private const val MIN_RSA_BITS = 2048

    private fun ed(jwk: Map<*, *>): PublicKey = ed25519Public(unb64(jwk["x"] as String))

    /** 원시 32바이트(RFC 8032) 공개키. */
    fun ed25519Public(raw: ByteArray): PublicKey {
        require(raw.size == 32)
        val odd = (raw[31].toInt() and 0x80) != 0
        val y = raw.copyOf().also { it[31] = (it[31].toInt() and 0x7f).toByte() }.reversedArray()
        return KeyFactory.getInstance("Ed25519").generatePublic(EdECPublicKeySpec(NamedParameterSpec.ED25519, EdECPoint(odd, BigInteger(1, y))))
    }
}
