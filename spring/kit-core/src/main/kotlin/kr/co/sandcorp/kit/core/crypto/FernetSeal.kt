package kr.co.sandcorp.kit.core.crypto

import kr.co.sandcorp.kit.core.errors.KitConfigError
import java.security.MessageDigest
import java.security.SecureRandom
import java.util.Base64
import javax.crypto.Cipher
import javax.crypto.Mac
import javax.crypto.spec.IvParameterSpec
import javax.crypto.spec.SecretKeySpec

/**
 * 되읽어야 하는 비밀의 봉인 — `KEY_ENCRYPTION_KEY` 의 SHA-256 을 키로 한 Fernet(AES-128-CBC + HMAC-SHA256, 토큰은 base64url).
 * TOTP 공유 비밀·서명 개인키(`kit-auth`)와 웹훅 서명 비밀(`kit-notify`)이 같은 봉인을 쓴다. 키가 없으면 쓰는 순간 [KitConfigError].
 */
class FernetSeal(private val keyEncryptionKey: String?, private val random: SecureRandom = SecureRandom()) {
    private fun key(): ByteArray {
        val raw = keyEncryptionKey ?: throw KitConfigError("sandcorp.kit.auth.key-encryption-key 가 없다")
        return MessageDigest.getInstance("SHA-256").digest(raw.toByteArray())
    }

    fun encrypt(value: ByteArray): String {
        val key = key()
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
        val key = key()
        val data = try {
            Base64.getUrlDecoder().decode(token)
        } catch (_: IllegalArgumentException) {
            throw KitConfigError(UNREADABLE)
        }
        if (data.size < MIN_SIZE || data[0] != 0x80.toByte()) throw KitConfigError(UNREADABLE)
        val body = data.copyOfRange(0, data.size - 32)
        if (!MessageDigest.isEqual(hmac(key.copyOfRange(0, 16), body), data.copyOfRange(data.size - 32, data.size))) throw KitConfigError(UNREADABLE)
        val cipher = Cipher.getInstance("AES/CBC/PKCS5Padding").apply {
            init(Cipher.DECRYPT_MODE, SecretKeySpec(key.copyOfRange(16, 32), "AES"), IvParameterSpec(body.copyOfRange(9, 25)))
        }
        return cipher.doFinal(body.copyOfRange(25, body.size))
    }

    /** 봉인 토큰 모양인가(앞 머리·길이만 본다) — 봉인 전의 옛 평문 값과 가르는 데 쓴다. */
    fun isSealed(value: String): Boolean {
        val data = try {
            Base64.getUrlDecoder().decode(value)
        } catch (_: IllegalArgumentException) {
            return false
        }
        return data.size >= MIN_SIZE && data[0] == 0x80.toByte()
    }

    private fun hmac(key: ByteArray, data: ByteArray): ByteArray = Mac.getInstance("HmacSHA256").run {
        init(SecretKeySpec(key, "HmacSHA256"))
        doFinal(data)
    }

    private companion object {
        const val MIN_SIZE = 57
        const val UNREADABLE = "KEY_ENCRYPTION_KEY 로 풀 수 없다 — 키가 바뀌었나"
    }
}
