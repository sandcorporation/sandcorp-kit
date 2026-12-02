package kr.co.sandcorp.kit.core

import jakarta.persistence.EntityManager
import kr.co.sandcorp.kit.core.clock.FixedClock
import kr.co.sandcorp.kit.core.clock.KitClock
import kr.co.sandcorp.kit.core.errors.KitConfigError
import kr.co.sandcorp.kit.core.errors.Transient
import kr.co.sandcorp.kit.core.events.EVENT_TOPIC
import kr.co.sandcorp.kit.core.events.EventCatalog
import kr.co.sandcorp.kit.core.events.EventDelivery
import kr.co.sandcorp.kit.core.events.EventEmitter
import kr.co.sandcorp.kit.core.events.EventEnvelope
import kr.co.sandcorp.kit.core.events.EventOutboxHandler
import kr.co.sandcorp.kit.core.events.EventTooOld
import kr.co.sandcorp.kit.core.events.Subscriber
import kr.co.sandcorp.kit.core.events.SubscriberRegistry
import kr.co.sandcorp.kit.core.outbox.Outbox
import kr.co.sandcorp.kit.core.outbox.OutboxHandlers
import kr.co.sandcorp.kit.core.outbox.OutboxService
import kr.co.sandcorp.kit.core.outbox.OutboxStatus
import kr.co.sandcorp.kit.core.outbox.OutboxWorker
import kr.co.sandcorp.kit.core.tenancy.TenantRuntime
import kr.co.sandcorp.kit.core.tenancy.TenantService
import org.junit.jupiter.api.AfterEach
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertNotNull
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.BeforeEach
import org.junit.jupiter.api.Test
import org.junit.jupiter.api.assertThrows
import org.springframework.beans.factory.annotation.Autowired
import org.springframework.boot.data.jpa.test.autoconfigure.DataJpaTest
import org.springframework.transaction.PlatformTransactionManager
import org.springframework.transaction.annotation.Propagation
import org.springframework.transaction.annotation.Transactional
import org.springframework.transaction.support.TransactionTemplate
import java.time.Duration
import java.time.Instant

/** `core.event` 발행·배달 — 업무 트랜잭션 안의 Outbox 행, 그룹마다 한 행, 처리기 등록, 워커 배달·재시도(spec/modules/core.md 「구독」). */
@DataJpaTest
@Transactional(propagation = Propagation.NOT_SUPPORTED)
class EventEmitTest {
    @Autowired lateinit var em: EntityManager

    @Autowired lateinit var transactions: PlatformTransactionManager

    @Autowired lateinit var tenants: TenantService

    private val start = Instant.parse("2026-03-02T09:00:00Z")
    private val name = "sheets.import.committed"
    private lateinit var handlers: OutboxHandlers
    private lateinit var registry: SubscriberRegistry
    private lateinit var emitter: EventEmitter
    private lateinit var worker: OutboxWorker
    private val calls = mutableListOf<String>()
    private var failFirst = false

    class Probe(private val calls: MutableList<String>, private val fail: () -> Boolean) {
        fun on(event: EventEnvelope) {
            calls += "${event.eventId}:${event.payload["id"]}"
            if (fail()) throw Transient("일시")
        }
    }

    @BeforeEach
    fun setup() {
        TransactionTemplate(transactions).executeWithoutResult {
            listOf("delete from ProcessedEvent", "delete from Outbox").forEach { em.createQuery(it).executeUpdate() }
        }
        calls.clear()
        failFirst = false
        handlers = OutboxHandlers()
        registry = SubscriberRegistry(EventCatalog())
        val probe = Probe(calls) { failFirst.also { failFirst = false } }
        val method = Probe::class.java.getMethod("on", EventEnvelope::class.java)
        registry.register(Subscriber(name, "demo.first", probe, method))
        registry.register(Subscriber(name, "demo.second", probe, method))
        val outbox = OutboxService(em, handlers, transactions)
        handlers.register(EVENT_TOPIC, EventOutboxHandler(registry, EventDelivery(em, transactions)))
        emitter = EventEmitter(EventCatalog(), registry, outbox)
        worker = OutboxWorker(em, transactions, handlers, tenants)
    }

    @AfterEach
    fun reset() = TenantRuntime.reset()

    private fun rows(): List<Outbox> = TransactionTemplate(transactions).execute { em.createQuery("select o from Outbox o order by o.idempotencyKey", Outbox::class.java).resultList }.orEmpty()

    private fun emit(block: () -> EventEnvelope = { emitter.emit(name, mapOf("id" to 7)) }): EventEnvelope = checkNotNull(TransactionTemplate(transactions).execute { block() })

    @Test
    fun `발행은 업무 트랜잭션 안에서 구독 그룹마다 Outbox 행 하나이고 롤백되면 행도 없다`() {
        val envelope = emit()
        val written = rows()
        assertEquals(2, written.size)
        assertEquals(setOf(envelope.key("demo.first"), envelope.key("demo.second")), written.map { it.idempotencyKey }.toSet())
        assertTrue(written.all { it.topic == EVENT_TOPIC && it.status == OutboxStatus.PENDING })
        assertEquals(setOf("demo.first", "demo.second"), written.map { it.payload["group"] }.toSet())
        assertNotNull(written.first().payload["envelope"])

        TransactionTemplate(transactions).executeWithoutResult { status ->
            emitter.emit(name, mapOf("id" to 8))
            status.setRollbackOnly()
        }
        assertEquals(2, rows().size, "롤백한 업무의 사건은 행이 없다")
    }

    @Test
    fun `구독자가 없는 사건은 행 0 이고 없는 이름은 설정 오류다`() {
        emit { emitter.emit("ai.run.completed", mapOf("id" to 1)) }
        assertEquals(0, rows().size)
        assertThrows<KitConfigError> { emitter.emit("no.such.event", emptyMap()) }
    }

    @Test
    fun `워커가 그룹마다 한 번씩 배달하고 다시 돌려도 더 부르지 않는다`() {
        val envelope = emit()
        worker.runOnce("w1")
        assertEquals(listOf("${envelope.eventId}:7", "${envelope.eventId}:7"), calls)
        assertTrue(rows().all { it.status == OutboxStatus.DONE })
        worker.runOnce("w1")
        assertEquals(2, calls.size)
    }

    @Test
    fun `구독자가 일시 실패하면 재시도에서 한 번 더 불리고 처리 표에는 한 번만 남는다`() {
        failFirst = true
        lateinit var envelope: EventEnvelope
        KitClock.fixed(start) { clock: FixedClock ->
            envelope = emit()
            worker.runOnce("w1")
            assertEquals(1, rows().count { it.status == OutboxStatus.PENDING && it.attempts == 1 }, "실패한 그룹은 재시도 대기: " + rows().map { "${it.status}/${it.attempts}/${it.lastError}" })
            clock.advance(Duration.ofMinutes(2).seconds)
            worker.runOnce("w1")
        }
        assertEquals(3, calls.size, "첫 시도(실패) + 재시도 + 다른 그룹")
        assertTrue(rows().all { it.status == OutboxStatus.DONE })
        val processed = TransactionTemplate(transactions).execute { em.createQuery("select count(p) from ProcessedEvent p where p.eventId = :id", Long::class.javaObjectType).setParameter("id", envelope.eventId).singleResult }
        assertEquals(2L, processed, "그룹마다 한 건")
    }

    @Test
    fun `수신 기한 밖 사건은 발행을 거부한다`() {
        val old = start.minus(Duration.ofDays(401))
        KitClock.fixed(start) {
            assertThrows<EventTooOld> { emit { emitter.emit(name, emptyMap(), source = "pg:acct1", eventId = "ext-1", occurredAt = old, stableOccurredAt = true) } }
        }
    }
}
