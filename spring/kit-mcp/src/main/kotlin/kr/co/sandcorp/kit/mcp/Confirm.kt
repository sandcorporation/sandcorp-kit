package kr.co.sandcorp.kit.mcp

import kr.co.sandcorp.kit.audit.AuditRecorder
import kr.co.sandcorp.kit.core.clock.KitClock
import kr.co.sandcorp.kit.core.errors.Rejected
import kr.co.sandcorp.kit.core.tenancy.Principal
import org.springframework.dao.DuplicateKeyException
import org.springframework.jdbc.core.JdbcTemplate
import org.springframework.transaction.PlatformTransactionManager
import org.springframework.transaction.TransactionDefinition
import org.springframework.transaction.support.TransactionTemplate
import java.security.MessageDigest
import java.security.SecureRandom
import java.time.Instant
import java.time.OffsetDateTime
import java.time.ZoneOffset
import java.util.Base64
import javax.crypto.Mac
import javax.crypto.spec.SecretKeySpec

/** 확인 토큰을 받지 않았다. 까닭([reason])은 보안 기록에만 — 응답에는 없다. MCP 감사는 `denied`. */
class ConfirmRejected(val reason: String) : Rejected("확인 토큰이 올바르지 않다 — 미리보기부터 다시 부른다", code = "invalid_confirm_token") {
    override val audit: String get() = "denied"
}

/**
 * `confirm_token` — 2단계 확인(spec/modules/mcp.md 「재확인」). 토큰 = base64url(본문) `.` base64url(HMAC-SHA256).
 * 쓴 `jti` 는 `kit_mcp_usedconfirmtoken` 에 남겨 한 번만 쓴다(실행 전에 쓴다 — 실행이 실패해도 다시 못 쓴다).
 * 이것은 같은 클라이언트가 바로 다시 부를 수 있는 **재확인**이지 사람 승인 증거가 아니다.
 */
class ConfirmTokens(
    private val jdbc: JdbcTemplate,
    transactions: PlatformTransactionManager,
    serverSecret: String,
    private val recorder: AuditRecorder?,
    private val random: SecureRandom = SecureRandom(),
) {
    private val separate = TransactionTemplate(transactions).apply { propagationBehavior = TransactionDefinition.PROPAGATION_REQUIRES_NEW }
    private val key: ByteArray = MessageDigest.getInstance("SHA-256").digest("$SALT:$serverSecret".toByteArray())

    fun issue(tool: String, principal: Principal, digest: String): Pair<String, Instant> {
        val expires = KitClock.now().plusSeconds(TTL)
        val claims = sortedMapOf(
            "tool" to tool, "tenant" to principal.tenantId.orEmpty(), "holder" to holder(principal), "args" to digest,
            "exp" to expires.epochSecond, "jti" to ByteArray(16).also(random::nextBytes).joinToString("") { "%02x".format(it) },
        )
        val body = Json.canonical(claims).toByteArray()
        return "${b64(body)}.${b64(sign(body))}" to expires
    }

    /** 맞으면 `jti` 를 쓴 것으로 남긴다. 틀리면 [ConfirmRejected]. */
    fun redeem(token: String, tool: String, principal: Principal, digest: String) {
        check(token, tool, principal, digest)?.let { throw ConfirmRejected(it) }
    }

    fun recordRejection(tool: String, failure: ConfirmRejected) {
        recorder?.recordSecurity("mcp.confirm", failure.reason, meta = mapOf("tool" to tool))
    }

    /** 만료가 지난 사용 기록을 지운다 — 그 `jti` 는 어차피 `expired` 로 거부된다. 지운 수. */
    fun purgeUsed(): Int = jdbc.update("DELETE FROM kit_mcp_usedconfirmtoken WHERE expires_at < ?", at(KitClock.now()))

    private fun check(token: String, tool: String, principal: Principal, digest: String): String? {
        if (!SHAPE.matches(token)) return "malformed"
        val (head, mac) = token.split('.', limit = 2)
        val body: ByteArray
        val signature: ByteArray
        try {
            body = Base64.getUrlDecoder().decode(head)
            signature = Base64.getUrlDecoder().decode(mac)
        } catch (_: IllegalArgumentException) {
            return "malformed"
        }
        if (!MessageDigest.isEqual(signature, sign(body))) return "signature"
        @Suppress("UNCHECKED_CAST")
        val claims = runCatching { Json.read(body) as Map<String, Any?> }.getOrNull() ?: return "malformed"
        if (claims["tool"] != tool) return "tool"
        if (claims["tenant"] != principal.tenantId.orEmpty() || claims["holder"] != holder(principal)) return "holder"
        if (claims["args"] != digest) return "args"
        val exp = (claims["exp"] as? Number)?.toLong() ?: return "malformed"
        val now = KitClock.now()
        if (now.epochSecond + now.nano / 1e9 > exp) return "expired"
        val jti = claims["jti"] as? String ?: return "malformed"
        return try {
            separate.executeWithoutResult {
                jdbc.update("INSERT INTO kit_mcp_usedconfirmtoken (jti, used_at, expires_at) VALUES (?, ?, ?)", jti, at(now), at(Instant.ofEpochSecond(exp)))
            }
            null
        } catch (_: DuplicateKeyException) {
            "reused"
        }
    }

    /** 토큰을 묶을 사람 — 사용자 위임이면 `user_id`, 클라이언트 자격이면 클라이언트. */
    private fun holder(principal: Principal): String = principal.userId ?: "client:${principal.clientId ?: principal.sub}"

    private fun sign(body: ByteArray): ByteArray = Mac.getInstance("HmacSHA256").run {
        init(SecretKeySpec(key, "HmacSHA256"))
        doFinal(body)
    }

    private fun b64(data: ByteArray): String = Base64.getUrlEncoder().withoutPadding().encodeToString(data)

    private fun at(instant: Instant): OffsetDateTime = OffsetDateTime.ofInstant(instant, ZoneOffset.UTC)

    companion object {
        const val TTL = 300L
        private const val SALT = "sandcorp_kit.mcp.confirm"
        private val SHAPE = Regex("[A-Za-z0-9_-]{1,2048}\\.[A-Za-z0-9_-]{1,128}")
    }
}
