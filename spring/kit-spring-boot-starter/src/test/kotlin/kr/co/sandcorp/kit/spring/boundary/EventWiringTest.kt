package kr.co.sandcorp.kit.spring.boundary

import kr.co.sandcorp.kit.core.events.EVENT_TOPIC
import kr.co.sandcorp.kit.core.events.EventEmitter
import kr.co.sandcorp.kit.core.outbox.OutboxHandlers
import kr.co.sandcorp.kit.core.outbox.OutboxWorker
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertNotNull
import org.junit.jupiter.api.Test
import org.springframework.beans.factory.annotation.Autowired
import org.springframework.transaction.PlatformTransactionManager
import org.springframework.transaction.support.TransactionTemplate

/** `core.event` — 스타터가 처리기를 등록하고 `@KitSubscriber` 를 모아, 업무 트랜잭션 안의 발행이 워커 배달로 구독자에게 한 번 닿는다. */
class EventWiringTest : BoundaryHarness() {
    @Autowired lateinit var emitter: EventEmitter

    @Autowired lateinit var handlers: OutboxHandlers

    @Autowired lateinit var worker: OutboxWorker

    @Autowired lateinit var subscriber: ProbeSubscriber

    @Autowired lateinit var transactions: PlatformTransactionManager

    @Test
    fun `발행은 처리기 등록 뒤 워커 배달로 구독자를 한 번 부르고 롤백하면 부르지 않는다`() {
        assertNotNull(handlers.forTopic(EVENT_TOPIC), "core.event 처리기가 등록돼 있다")
        subscriber.seen.clear()
        TransactionTemplate(transactions).executeWithoutResult { status ->
            emitter.emit("sheets.import.committed", mapOf("id" to 1))
            status.setRollbackOnly()
        }
        worker.runOnce("boundary")
        assertEquals(emptyList<String>(), subscriber.seen, "롤백한 업무의 사건은 배달되지 않는다")
        val envelope = checkNotNull(TransactionTemplate(transactions).execute { emitter.emit("sheets.import.committed", mapOf("id" to 2)) })
        worker.runOnce("boundary")
        worker.runOnce("boundary")
        assertEquals(listOf("${envelope.eventId}:2"), subscriber.seen)
    }
}
