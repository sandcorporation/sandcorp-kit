package kr.co.sandcorp.kit.notify

import kr.co.sandcorp.kit.core.effects.guardEffect
import kr.co.sandcorp.kit.core.errors.KitConfigError
import kr.co.sandcorp.kit.core.errors.NeedsHuman
import kr.co.sandcorp.kit.core.errors.Rejected
import kr.co.sandcorp.kit.core.errors.Transient
import kr.co.sandcorp.kit.core.ext.AccountRef
import kr.co.sandcorp.kit.core.ext.AdapterSpec
import java.security.MessageDigest

/** 보낼 메일 한 통. [messageId] 는 멱등 키에서 정한다 — 같은 키면 같은 값이라 받는 쪽이 중복을 알아본다. */
data class Mail(val from: String, val to: String, val subject: String, val body: String, val messageId: String)

/** SMTP 세션이 어디서 어떻게 실패했나. [afterData] 는 `DATA` 를 보낸 뒤라서 서버가 메일을 받았는지 모른다. */
class MailFailure(val kind: Kind, val afterData: Boolean = false, val code: Int = 0, val codes: List<Int> = emptyList(), message: String = "") :
    Exception(message.ifEmpty { "SMTP 실패($kind, afterData=$afterData, code=$code)" }) {
    enum class Kind { REFUSED, TIMEOUT, DISCONNECTED, REPLY, RECIPIENTS }
}

/**
 * 메일 전송기 — SMTP 세션을 연다. 접수(250) **뒤**의 연결 닫기 실패는 구현이 삼킨다(보낸 결과에 쓰지 않는다).
 * 실패는 [MailFailure] 로 올린다.
 */
fun interface MailTransport {
    fun deliver(mail: Mail)
}

/** `Message-ID` — `<sha256(멱등 키) 앞 32자@보낸이 도메인>`. */
fun messageId(idempotencyKey: String, from: String): String {
    val digest = MessageDigest.getInstance("SHA-256").digest(idempotencyKey.toByteArray()).joinToString("") { "%02x".format(it) }.take(32)
    val domain = from.substringAfterLast('@', "").ifEmpty { "localhost" }
    return "<$digest@$domain>"
}

/**
 * SMTP 메일 채널 — SMTP 는 보낸 메일을 다시 조회할 수 없다(능력 없음). 오류 분류: DATA 앞 연결 끊김·시간 초과·응답 4xx·수신자 전원 4xx →
 * 일시, 응답 5xx·수신자 거절 → 영구, DATA 를 보낸 뒤 끊김·시간 초과 → 모름(`unknown`, 다시 보내지 않음).
 * 계정 옵션 `FROM` 이 보낸이다. 전송기는 [NotifyRuntime.mail].
 */
@AdapterSpec(fake = false, name = "smtp")
class SmtpChannel(options: Map<String, Any?>, account: AccountRef) : ChannelAdapter(options, account) {
    override fun send(message: Message): SendResult {
        guardEffect("채널 send")
        val transport = NotifyRuntime.mail ?: throw KitConfigError("메일 전송기가 없다 — NotifyRuntime.mail 또는 sandcorp.kit.notify.mail 설정")
        val from = option("FROM")
        val id = messageId(message.idempotencyKey, from)
        try {
            transport.deliver(Mail(from, message.recipient, message.subject, message.body, id))
        } catch (failure: MailFailure) {
            throw classify(failure)
        }
        return SendResult(id)
    }

    private fun classify(failure: MailFailure): Exception = when {
        failure.kind == MailFailure.Kind.RECIPIENTS ->
            if (failure.codes.isNotEmpty() && failure.codes.all { it in 400..499 }) Transient(failure.message.orEmpty()) else Rejected(failure.message.orEmpty())
        failure.kind == MailFailure.Kind.REPLY -> if (failure.code in 400..499) Transient(failure.message.orEmpty()) else Rejected(failure.message.orEmpty())
        failure.afterData -> NeedsHuman("DATA 뒤 ${failure.kind}: ${failure.message}") // 받았는지 모른다
        else -> Transient("${failure.kind}: ${failure.message}") // DATA 앞 — 서버가 메일을 받지 않았다
    }
}
