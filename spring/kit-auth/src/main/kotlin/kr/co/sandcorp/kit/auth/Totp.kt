package kr.co.sandcorp.kit.auth

import java.nio.ByteBuffer
import java.security.MessageDigest
import javax.crypto.Mac
import javax.crypto.spec.SecretKeySpec

/** RFC 6238 — HMAC-SHA-1, 30초 칸, 6자리. 같은 칸 이하의 코드는 다시 받지 않는다(재생 방지). */
object Totp {
    const val STEP_SECONDS = 30L
    const val DIGITS = 6
    private const val BASE32 = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"

    fun step(unix: Long): Long = Math.floorDiv(unix, STEP_SECONDS)

    fun code(secret: ByteArray, unix: Long): String = codeAt(secret, step(unix))

    private fun codeAt(secret: ByteArray, step: Long): String {
        val mac = Mac.getInstance("HmacSHA1").apply { init(SecretKeySpec(secret, "HmacSHA1")) }
        val hash = mac.doFinal(ByteBuffer.allocate(8).putLong(step).array())
        val offset = hash[hash.size - 1].toInt() and 0x0f
        val binary = ((hash[offset].toInt() and 0x7f) shl 24) or
            ((hash[offset + 1].toInt() and 0xff) shl 16) or
            ((hash[offset + 2].toInt() and 0xff) shl 8) or
            (hash[offset + 3].toInt() and 0xff)
        return (binary % 1_000_000).toString().padStart(DIGITS, '0')
    }

    /** 지금 칸과 앞뒤 한 칸까지. 받으면 그 칸 번호, 아니면 null. [lastStep] 이하의 칸은 이미 쓴 것이다. */
    fun match(secret: ByteArray, code: String, unix: Long, lastStep: Long): Long? {
        if (code.length != DIGITS || !code.all { it in '0'..'9' }) return null
        val now = step(unix)
        var found: Long? = null
        for (candidate in longArrayOf(now - 1, now, now + 1)) {
            // 모든 칸을 같은 비용으로 비교한다(상수 시간).
            val ok = MessageDigest.isEqual(codeAt(secret, candidate).toByteArray(), code.toByteArray())
            if (ok && candidate > lastStep && found == null) found = candidate
        }
        return found
    }

    fun newSecret(random: java.security.SecureRandom = java.security.SecureRandom()): ByteArray =
        ByteArray(20).also(random::nextBytes)

    fun base32(bytes: ByteArray): String {
        val out = StringBuilder()
        var buffer = 0
        var bits = 0
        for (b in bytes) {
            buffer = (buffer shl 8) or (b.toInt() and 0xff)
            bits += 8
            while (bits >= 5) {
                out.append(BASE32[(buffer shr (bits - 5)) and 31])
                bits -= 5
            }
        }
        if (bits > 0) out.append(BASE32[(buffer shl (5 - bits)) and 31])
        return out.toString()
    }

    fun fromBase32(text: String): ByteArray {
        val out = java.io.ByteArrayOutputStream()
        var buffer = 0
        var bits = 0
        for (c in text.trimEnd('=').uppercase()) {
            val v = BASE32.indexOf(c)
            require(v >= 0) { "base32 가 아닌 글자" }
            buffer = (buffer shl 5) or v
            bits += 5
            if (bits >= 8) {
                out.write((buffer shr (bits - 8)) and 0xff)
                bits -= 8
            }
        }
        return out.toByteArray()
    }

    fun otpauthUri(issuer: String, account: String, secretBase32: String): String {
        fun enc(s: String) = java.net.URLEncoder.encode(s, Charsets.UTF_8).replace("+", "%20")
        return "otpauth://totp/${enc(issuer)}:${enc(account)}?secret=$secretBase32&issuer=${enc(issuer)}&algorithm=SHA1&digits=$DIGITS&period=$STEP_SECONDS"
    }
}
