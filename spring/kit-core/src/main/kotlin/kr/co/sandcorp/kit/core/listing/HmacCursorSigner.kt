package kr.co.sandcorp.kit.core.listing

import java.security.MessageDigest
import java.util.Base64
import javax.crypto.Mac
import javax.crypto.spec.SecretKeySpec

/** HMAC-SHA256 으로 서명하는 [CursorSigner] — 키는 서버 비밀과 솔트에서 유도한다. 서명은 복호화한 바이트가 아니라 글 그대로 견준다(끝 글자의 남는 비트 변조도 거른다). */
class HmacCursorSigner(serverSecret: String, salt: String = "sandcorp_kit.listing.cursor") : CursorSigner {
    private val key: ByteArray = MessageDigest.getInstance("SHA-256").digest("$salt:$serverSecret".toByteArray())

    override fun sign(payload: String): String {
        val body = B64.encodeToString(payload.toByteArray())
        return "$body.${mac(body)}"
    }

    override fun verify(token: String): String? {
        val dot = token.lastIndexOf('.')
        if (dot <= 0 || dot == token.lastIndex) return null
        val body = token.substring(0, dot)
        if (!MessageDigest.isEqual(mac(body).toByteArray(), token.substring(dot + 1).toByteArray())) return null
        return runCatching { String(Base64.getUrlDecoder().decode(body)) }.getOrNull()
    }

    private fun mac(body: String): String = B64.encodeToString(
        Mac.getInstance("HmacSHA256").run {
            init(SecretKeySpec(key, "HmacSHA256"))
            doFinal(body.toByteArray())
        },
    )

    private companion object {
        val B64: Base64.Encoder = Base64.getUrlEncoder().withoutPadding()
    }
}
