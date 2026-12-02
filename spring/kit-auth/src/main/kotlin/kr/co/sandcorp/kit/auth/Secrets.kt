package kr.co.sandcorp.kit.auth

import kr.co.sandcorp.kit.core.errors.KitConfigError
import java.security.MessageDigest
import java.security.SecureRandom
import java.util.Base64
import javax.crypto.Cipher
import javax.crypto.Mac
import javax.crypto.spec.IvParameterSpec
import javax.crypto.spec.SecretKeySpec

/**
 * 비밀 저장(`spec/modules/auth.md` 「비밀 저장」).
 * - 일회 값(재설정 링크·인가 코드·리프레시 토큰·확인 코드): [hash] — `HMAC-SHA256(key = SHA-256("sandcorp-kit:auth:" + 서버 비밀), "<용도>:" + 값)` 16진만 저장.
 * - 되읽어야 하는 비밀(TOTP 공유 비밀·서명 개인키): [encrypt]/[decrypt] — `KEY_ENCRYPTION_KEY` 의 SHA-256 을 키로 한 Fernet(AES-128-CBC + HMAC).
 */
class AuthSecrets(serverSecret: String, private val keyEncryptionKey: String? = null, private val random: SecureRandom = SecureRandom()) {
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

    private fun fernetKey(): ByteArray {
        val raw = keyEncryptionKey ?: throw KitConfigError("sandcorp.kit.auth.key-encryption-key 가 없다")
        return MessageDigest.getInstance("SHA-256").digest(raw.toByteArray())
    }

    fun encrypt(value: ByteArray): String {
        val key = fernetKey()
        val iv = ByteArray(16).also(random::nextBytes)
        val cipher = Cipher.getInstance("AES/CBC/PKCS5Padding").apply { init(Cipher.ENCRYPT_MODE, SecretKeySpec(key.copyOfRange(16, 32), "AES"), IvParameterSpec(iv)) }
        val body = java.io.ByteArrayOutputStream().apply {
            write(0x80)
            write(java.nio.ByteBuffer.allocate(8).putLong(System.currentTimeMillis() / 1000).array())
            write(iv)
            write(cipher.doFinal(value))
        }.toByteArray()
        return Base64.getUrlEncoder().encodeToString(body + hmac(key.copyOfRange(0, 16), body))
    }

    fun decrypt(token: String): ByteArray {
        val key = fernetKey()
        val data = try {
            Base64.getUrlDecoder().decode(token)
        } catch (_: IllegalArgumentException) {
            throw KitConfigError("KEY_ENCRYPTION_KEY 로 풀 수 없다 — 키가 바뀌었나")
        }
        if (data.size < 57 || data[0] != 0x80.toByte()) throw KitConfigError("KEY_ENCRYPTION_KEY 로 풀 수 없다 — 키가 바뀌었나")
        val body = data.copyOfRange(0, data.size - 32)
        if (!MessageDigest.isEqual(hmac(key.copyOfRange(0, 16), body), data.copyOfRange(data.size - 32, data.size))) {
            throw KitConfigError("KEY_ENCRYPTION_KEY 로 풀 수 없다 — 키가 바뀌었나")
        }
        val cipher = Cipher.getInstance("AES/CBC/PKCS5Padding").apply {
            init(Cipher.DECRYPT_MODE, SecretKeySpec(key.copyOfRange(16, 32), "AES"), IvParameterSpec(body.copyOfRange(9, 25)))
        }
        return cipher.doFinal(body.copyOfRange(25, body.size))
    }

    private fun hmac(key: ByteArray, data: ByteArray): ByteArray = Mac.getInstance("HmacSHA256").run {
        init(SecretKeySpec(key, "HmacSHA256"))
        doFinal(data)
    }
}
