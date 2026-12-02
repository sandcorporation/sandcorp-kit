package kr.co.sandcorp.kit.auth.testing

import kr.co.sandcorp.kit.auth.Jwt
import kr.co.sandcorp.kit.auth.SigningKeys
import java.security.KeyFactory
import java.security.KeyPair
import java.security.MessageDigest
import java.security.interfaces.RSAPrivateCrtKey
import java.security.spec.PKCS8EncodedKeySpec
import java.security.spec.RSAPublicKeySpec
import java.util.Base64

/** 시험 고정 키 — 키 생성 CPU 를 쓰지 않는다. **운영에서 쓰지 않는다**(저장소에 공개된 키다). */
object TestKeys {
    const val ED_KID = "kit-test-ed25519-1"
    const val RSA_KID = "kit-test-rsa-1"

    // 고정 시드(0..31)의 Ed25519 — PKCS8 접두 + 시드, 공개키는 시드에서 유도한 값.
    private const val ED_PUBLIC_HEX = "03a107bff3ce10be1d70dd18e74bc09967e4d6309ba50d5f1ddc8664125531b8"

    fun ed25519(): KeyPair {
        val prefix = "302e020100300506032b657004220420".chunked(2).map { it.toInt(16).toByte() }.toByteArray()
        val private = KeyFactory.getInstance("Ed25519").generatePrivate(PKCS8EncodedKeySpec(prefix + ByteArray(32) { it.toByte() }))
        return KeyPair(Jwt.ed25519Public(ED_PUBLIC_HEX.chunked(2).map { it.toInt(16).toByte() }.toByteArray()), private)
    }

    fun rsa(): KeyPair {
        val pem = TestKeys::class.java.getResourceAsStream("/kit-auth/test-rsa.pem")!!.readBytes().toString(Charsets.US_ASCII)
        val der = Base64.getMimeDecoder().decode(pem.lines().filter { !it.startsWith("-----") }.joinToString(""))
        val private = KeyFactory.getInstance("RSA").generatePrivate(PKCS8EncodedKeySpec(der)) as RSAPrivateCrtKey
        return KeyPair(KeyFactory.getInstance("RSA").generatePublic(RSAPublicKeySpec(private.modulus, private.publicExponent)), private)
    }

    /** 인가 서버에 시험 고정 키(EdDSA·RS256)를 활성 키로 넣는다. */
    fun install(keys: SigningKeys) {
        keys.install(ED_KID, "EdDSA", ed25519())
        keys.install(RSA_KID, "RS256", rsa())
    }

    /** `(verifier, S256 challenge)`. */
    fun pkcePair(verifier: String = "kit-test-verifier-0123456789abcdefghijklmnopqrstuvwxyz"): Pair<String, String> =
        verifier to Jwt.b64(MessageDigest.getInstance("SHA-256").digest(verifier.toByteArray(Charsets.US_ASCII)))
}
