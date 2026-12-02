package kr.co.sandcorp.kit.notify

import jakarta.persistence.EntityManager
import kr.co.sandcorp.kit.core.clock.KitClock
import kr.co.sandcorp.kit.core.phone.InvalidPhone
import kr.co.sandcorp.kit.core.errors.KitConfigError
import kr.co.sandcorp.kit.core.errors.NeedsHuman
import kr.co.sandcorp.kit.core.errors.Rejected
import kr.co.sandcorp.kit.core.errors.Transient
import kr.co.sandcorp.kit.core.ext.AccountRef
import kr.co.sandcorp.kit.core.ext.KitSlotResolver
import kr.co.sandcorp.kit.core.ext.RecordedAccountMissing
import kr.co.sandcorp.kit.core.ext.adapterSpec
import kr.co.sandcorp.kit.core.outbox.Outbox
import kr.co.sandcorp.kit.core.outbox.OutboxHandler
import kr.co.sandcorp.kit.core.outbox.OutboxService
import kr.co.sandcorp.kit.core.outbox.OutboxStatus
import kr.co.sandcorp.kit.core.outbox.Seen
import kr.co.sandcorp.kit.core.phone.parsePhone
import kr.co.sandcorp.kit.core.tenancy.TenantRuntime
import org.slf4j.LoggerFactory
import org.springframework.transaction.PlatformTransactionManager
import org.springframework.transaction.support.TransactionTemplate
import java.time.Duration

/** 접수 뒤 상태 조회 시각(접수부터 분). 마지막에도 미확정이면 unknown·운영 알림. */
val STATUS_AFTER_MINUTES = listOf(10L, 30L, 120L, 360L, 1440L)

/** 결과 웹훅이 예약한 조회(뒤따르는 조회를 더 잡지 않는다). */
const val WEBHOOK_STEP = -1

/**
 * Outbox topic `notify.send` 와 `notify.status` 처리기. 처리기는 워커가 행의 테넌트 문맥을 연 채로 부른다.
 * 첫 발송은 `sending` 과 같은 저장으로 계정을 고정하고, 재시도·상태 조회·웹훅 재조회는 고정한 계정으로 한다.
 */
class NotifyDelivery(
    private val em: EntityManager,
    transactions: PlatformTransactionManager,
    private val outbox: OutboxService,
    private val service: NotifyService,
    private val resolver: KitSlotResolver,
    private val events: NotifyEvents = NotifyEvents.NONE,
) {
    private val tx = TransactionTemplate(transactions)
    private val ops = LoggerFactory.getLogger("sandcorp.kit.ops")
    private val log = LoggerFactory.getLogger(NotifyDelivery::class.java)
    private val slot get() = NotifySlots.CHANNEL

    val sendHandler: OutboxHandler = SendHandler()
    val statusHandler: OutboxHandler = StatusHandler()

    private fun load(id: Long): Message =
        em.createQuery("select m from Message m where m.id = :id", Message::class.java).setParameter("id", id).singleResult

    private fun messageId(row: Outbox): Long = (row.payload["message_id"] as Number).toLong()

    /** 상태를 쓰는 한 걸음 — 같은 트랜잭션 안에서 읽고 바꾼다. */
    private fun <T> update(id: Long, block: (Message) -> T): T = checkNotNull(tx.execute { block(load(id)) })

    private fun recorded(message: Message): Channel = resolver.resolveRecorded(slot, message.channel, TenantRuntime.currentOrNull()?.id, message.adapter, message.accountId)

    private fun supportsRecorded(message: Message, capability: String): Boolean =
        adapterSpec(recorded(message).javaClass)?.capabilities?.contains(capability) == true

    /** 기록의 계정을 쓸 수 없다(설정에 없음·`tenants` 밖 등) — 다른 계정으로 대신하지 않고 unknown·운영 알림. */
    private fun missing(id: Long, error: Throwable) {
        ops.error("알림 {}: 고정된 계정을 찾지 못했다 — unknown ({})", id, error.message)
        fail(id, MessageStatus.UNKNOWN, "설정 오류(${error.javaClass.simpleName})", fall = false)
    }

    private fun accept(id: Long, result: SendResult) {
        update(id) { m ->
            m.status = MessageStatus.ACCEPTED
            m.providerId = result.providerId
            m.acceptedAt = KitClock.now()
            m.error = ""
            events.emit("notify.message.sent", id)
            if (supportsRecorded(m, TRACKS_DELIVERY)) scheduleStatus(m, 0)
        }
    }

    /** 접수 뒤 `STATUS_AFTER_MINUTES[step]` 분에 상태를 조회한다(웹훅 누락 복구, jobs 비의존). */
    fun scheduleStatus(message: Message, step: Int) {
        val accepted = message.acceptedAt ?: KitClock.now()
        outbox.enqueue(
            STATUS_TOPIC, mapOf("message_id" to message.id, "step" to step), "status:${message.id}:$step",
            accepted.plus(Duration.ofMinutes(STATUS_AFTER_MINUTES[step])),
        )
    }

    private fun fail(id: Long, status: String, error: String, fall: Boolean = true) {
        update(id) { m ->
            m.status = status
            m.error = error.take(2000)
            if (status == MessageStatus.FAILED) {
                events.emit("notify.message.failed", id)
                if (fall) fallBack(m)
            }
        }
    }

    /**
     * 알림톡 최종 실패 → 키트가 대체 문구로 SMS/LMS 를 한 번 만든다(`fallback_of` 유일). 어느 키로 넘어가는지는 Slot 대체 사슬,
     * `sms` 는 길이에 따라 `lms`. 수신 거부 검사·채널 정책을 발송 입구와 같게 거친다.
     */
    fun fallBack(message: Message): Message? {
        val chain = slot.chain(message.channel)
        val template = message.template
        if (chain.size < 2 || template == null || template.fallbackTemplate.isEmpty()) return null
        try {
            parsePhone(message.recipient)
        } catch (_: InvalidPhone) {
            return null // 같은 번호로 대체할 수 없다
        }
        if (template.purpose == Purpose.AD && service.optedOut(message.recipient)) {
            log.info("알림 {}: 수신 거부 받는이 — 대체 발송 안 함", message.id)
            return null
        }
        val already = em.createQuery("select count(m) from Message m where m.fallbackOf = :o", Long::class.javaObjectType).setParameter("o", message).singleResult
        if (already > 0) return null // 이미 대체했다
        val body = render(template.fallbackTemplate, message.vars)
        val channel = if (chain[1] == ChannelKind.SMS || chain[1] == ChannelKind.LMS) service.textChannel(body) else chain[1]
        val fallback = Message(
            recipient = message.recipient, channel = channel, template = template, vars = message.vars, body = body,
            idempotencyKey = "fallback:${message.id}", relatedType = message.relatedType, relatedId = message.relatedId, fallbackOf = message,
        )
        return try {
            service.queueMessage(fallback, KitClock.now())
        } catch (error: InvalidPhone) { // 새 채널의 정책이 거부 — 원 메시지 failed 그대로
            ops.warn("알림 {}: 대체 채널 {} 정책 거부({})", message.id, fallback.channel, error.message)
            null
        }
    }

    private inner class SendHandler : OutboxHandler {
        override fun send(row: Outbox) {
            val id = messageId(row)
            val message = load(id)
            if (message.status != MessageStatus.QUEUED && message.status != MessageStatus.SENDING) return // 취소됐거나 이미 끝남
            if (message.adapter.isEmpty() && message.status == MessageStatus.SENDING) {
                val error = RecordedAccountMissing("알림 $id: 계정이 빈 옛 행 — 지금 바인딩으로 다시 보내지 않는다")
                missing(id, error)
                throw error
            }
            try {
                update(id) { m ->
                    m.status = MessageStatus.SENDING
                    m.attempts += 1
                    if (m.adapter.isEmpty()) { // 첫 발송 — 계정을 `sending` 과 같은 저장으로 고정한다
                        val ref: AccountRef = resolver.pin(slot, m.channel)
                        m.adapter = ref.adapter
                        m.accountId = ref.id
                    }
                }
            } catch (error: KitConfigError) {
                // 고정 실패 — 위 저장이 롤백됐으니 시도 횟수를 올려 실패로 적는다(대체 발송 없음).
                update(id) { m -> m.attempts += 1 }
                fail(id, MessageStatus.FAILED, "설정 오류(${error.javaClass.simpleName})", fall = false)
                throw error
            }
            val sending = load(id)
            if (sending.channel in ChannelKind.PHONE) {
                try {
                    parsePhone(sending.recipient)
                } catch (error: InvalidPhone) { // 옛 대기 행 — 같은 번호로 대체할 수 없다
                    fail(id, MessageStatus.FAILED, error.code, fall = false)
                    throw error
                }
            }
            val result = try {
                recorded(sending).send(sending)
            } catch (error: RecordedAccountMissing) {
                missing(id, error)
                throw error
            } catch (error: Transient) {
                update(id) { m ->
                    m.status = MessageStatus.QUEUED
                    m.error = error.message.orEmpty().take(2000)
                }
                throw error
            } catch (error: Rejected) {
                fail(id, MessageStatus.FAILED, error.message.orEmpty())
                throw error
            } catch (error: KitConfigError) { // 설정 오류 — failed, 대체 발송 금지
                fail(id, MessageStatus.FAILED, "설정 오류(${error.javaClass.simpleName})", fall = false)
                throw error
            } catch (error: NeedsHuman) {
                throw error // 워커가 unknown, `failed()` 가 Message unknown
            }
            accept(id, result)
        }

        override fun lookup(row: Outbox): Seen {
            val id = messageId(row)
            val message = load(id)
            if (message.status in MessageStatus.FINAL || message.status == MessageStatus.CANCELLED) return Seen.DONE
            if (message.adapter.isEmpty()) {
                // 계정이 빈 행 — 고정은 `sending` 과 같은 저장이라 이 행은 고정 전 옛 행이다.
                if (message.status == MessageStatus.QUEUED) return Seen.NOT_FOUND // 앞 시도가 내보내기 전에 되돌렸다 — 효과 없음
                missing(id, RecordedAccountMissing("알림 $id: 계정이 빈 옛 행"))
                return Seen.UNKNOWN
            }
            val found = try {
                if (!supportsRecorded(message, LOOKUP)) return Seen.UNKNOWN
                recorded(message).lookup(message.idempotencyKey)
            } catch (error: KitConfigError) { // 기록 해석 거부 — 보냈는지 모르니 failed 가 아니다
                missing(id, error)
                return Seen.UNKNOWN
            }
            if (found == null) return Seen.NOT_FOUND
            accept(id, found)
            return Seen.DONE
        }

        override fun failed(row: Outbox, error: String) {
            val id = messageId(row)
            val message = load(id)
            if (message.status in MessageStatus.FINAL || message.status == MessageStatus.FAILED || message.status == MessageStatus.UNKNOWN) return
            fail(id, if (row.status == OutboxStatus.UNKNOWN) MessageStatus.UNKNOWN else MessageStatus.FAILED, error)
        }
    }

    private inner class StatusHandler : OutboxHandler {
        override fun send(row: Outbox) {
            val id = messageId(row)
            val message = load(id)
            if (message.status != MessageStatus.ACCEPTED) return // 이미 최종이거나 취소 — 남은 조회는 할 일 없이 끝난다
            val result = try {
                recorded(message).status(message.providerId) // Transient → 재시도
            } catch (error: KitConfigError) { // 기록 해석 거부 — 접수됐으니 failed 가 아니다
                missing(id, error)
                return
            }
            if (result == Delivery.DELIVERED) {
                update(id) { m ->
                    m.status = MessageStatus.DELIVERED
                    m.deliveredAt = KitClock.now()
                    events.emit("notify.message.delivered", id)
                }
                return
            }
            if (result == Delivery.FAILED) {
                fail(id, MessageStatus.FAILED, "대행사 조회: 실패")
                return
            }
            val step = (row.payload["step"] as? Number)?.toInt() ?: 0
            if (step == WEBHOOK_STEP) return
            if (step + 1 < STATUS_AFTER_MINUTES.size) {
                update(id) { m -> scheduleStatus(m, step + 1) }
                return
            }
            ops.error("알림 {}: 24시간 뒤에도 전달 미확정 — unknown", id)
            fail(id, MessageStatus.UNKNOWN, "24시간 미확정")
        }

        override fun lookup(row: Outbox): Seen = Seen.NOT_FOUND // 조회는 다시 해도 된다

        override fun failed(row: Outbox, error: String) {
            ops.error("알림 상태 조회 {} 실패: {}", row.id, error)
        }
    }
}
