package kr.co.sandcorp.kit.auth

import kr.co.sandcorp.kit.core.crypto.FernetSeal
import java.security.MessageDigest
import java.security.SecureRandom
import javax.crypto.Mac
import javax.crypto.spec.SecretKeySpec

/**
 * 비밀 저장(`spec/modules/auth.md` 「비밀 저장」).
 * - 일회 값(재설정 링크·인가 코드·리프레시 토큰·확인 코드): [hash] — `HMAC-SHA256(key = SHA-256("sandcorp-kit:auth:" + 서버 비밀), "<용도>:" + 값)` 16진만 저장.
 * - 되읽어야 하는 비밀(TOTP 공유 비밀·서명 개인키): [encrypt]/[decrypt] — `KEY_ENCRYPTION_KEY` 의 SHA-256 을 키로 한 Fernet(AES-128-CBC + HMAC).
 */
class AuthSecrets(serverSecret: String, keyEncryptionKey: String? = null, private val random: SecureRandom = SecureRandom()) {
    private val hashKey: ByteArray = MessageDigest.getInstance("SHA-256").digest("sandcorp-kit:auth:$serverSecret".toByteArray())

    fun hash(value: String): String = Mac.getInstance("HmacSHA256").run {
        init(SecretKeySpec(hashKey, "HmacSHA256"))
        doFinal(value.toByteArray()).joinToString("") { "%02x".format(it) }
    }

    /** 유예가 켜진 발급자의 후속 리프레시 토큰 — 옛 토큰에서 서버 비밀(HMAC)로 정해져 같은 값을 다시 줄 수 있다(저장은 해시만). */
    fun successorRefresh(previous: String): String = Mac.getInstance("HmacSHA256").run {
        init(SecretKeySpec(hashKey, "HmacSHA256"))
        Jwt.b64(doFinal("refresh-successor:$previous".toByteArray()))
    }

    fun newSecret(bytes: Int = 32): String = ByteArray(bytes).also(random::nextBytes).let { Jwt.b64(it) }

    private val seal = FernetSeal(keyEncryptionKey, random)

    fun encrypt(value: ByteArray): String = seal.encrypt(value)

    fun decrypt(token: String): ByteArray = seal.decrypt(token)
}
