package kr.co.sandcorp.kit.notify

import kr.co.sandcorp.kit.core.effects.guardEffect
import kr.co.sandcorp.kit.core.ext.AccountRef
import kr.co.sandcorp.kit.core.ext.AdapterSpec
import kr.co.sandcorp.kit.core.ids.Ulid
import java.util.concurrent.ConcurrentLinkedDeque

/** fake 가 보낸 것 한 건. */
data class Sent(
    val channel: String,
    val recipient: String,
    val subject: String,
    val body: String,
    val idempotencyKey: String,
    val providerId: String,
    val accountId: String = "default",
)

/** 보낸 뒤 완료 기록 전에 프로세스가 죽는 흉내(`FakeChannel.crashAfterSend`). */
class SimulatedCrash : Error("보낸 뒤 완료 기록 전에 프로세스가 죽었다")

/**
 * fake 채널 — 시험·데모용(원칙 「외부 연동마다 가짜」). 보낸 것을 [sent] 에 쌓고 멱등 키로 다시 조회한다.
 * [fail] 에 넣은 오류를 차례로 하나씩 던지고(보내지 않음), [crashAfterSend] 가 n 이면 n 번째 발송을 기록한 뒤 [SimulatedCrash] 를 던진다.
 * [results] 는 providerId → 최종 결과(없으면 아직 `pending`).
 */
@AdapterSpec(fake = true, capabilities = [LOOKUP, TRACKS_DELIVERY], name = "fake")
open class FakeChannel(options: Map<String, Any?>, account: AccountRef) : ChannelAdapter(options, account) {
    /** 시험이 직접 만든 인스턴스는 `fake-1`… 차례 번호, 경계가 만든 인스턴스(해석마다 새로)는 ULID. */
    var numbered: Boolean = false
    val sent = mutableListOf<Sent>()
    val fail = mutableListOf<Throwable>()
    var crashAfterSend = 0
    val results = mutableMapOf<String, Delivery>()
    val statusCalls = mutableListOf<String>()

    override fun send(message: Message): SendResult {
        guardEffect("채널 send")
        if (fail.isNotEmpty()) throw fail.removeAt(0)
        val providerId = if (numbered) "fake-${sent.size + 1}" else "fake-${Ulid.next()}"
        val item = Sent(message.channel, address(message), message.subject, message.body, message.idempotencyKey, providerId, account.id)
        sent += item
        JOURNAL.addLast(item)
        while (JOURNAL.size > 1000) JOURNAL.pollFirst()
        if (crashAfterSend == sent.size) throw SimulatedCrash()
        return SendResult(providerId)
    }

    override fun status(providerId: String): Delivery {
        statusCalls += providerId
        return results[providerId] ?: Delivery.PENDING
    }

    override fun lookup(idempotencyKey: String): SendResult? {
        val mine = if (numbered) sent.toList() else JOURNAL.filter { it.accountId == account.id }
        return mine.firstOrNull { it.idempotencyKey == idempotencyKey }?.let { SendResult(it.providerId) }
    }

    companion object {
        /** 경계가 만든 인스턴스(해석마다 새로)까지 모든 fake 발송 — 계정 ID 를 남긴다(데모·시험이 읽는다). */
        val JOURNAL = ConcurrentLinkedDeque<Sent>()
    }
}
