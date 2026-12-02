package kr.co.sandcorp.kit.core

import kr.co.sandcorp.kit.conformance.Vectors
import kr.co.sandcorp.kit.core.clock.KitClock
import kr.co.sandcorp.kit.core.effects.SubscriberSideEffect
import kr.co.sandcorp.kit.core.errors.KitConfigError
import kr.co.sandcorp.kit.core.events.DeadlineBasis
import kr.co.sandcorp.kit.core.events.EventCatalog
import kr.co.sandcorp.kit.core.events.EventDelivery
import kr.co.sandcorp.kit.core.events.EventDelivery.Result
import kr.co.sandcorp.kit.core.events.EventEnvelope
import kr.co.sandcorp.kit.core.events.EventTooOld
import kr.co.sandcorp.kit.core.events.KIT_EVENTS
import kr.co.sandcorp.kit.core.events.KitSubscriber
import kr.co.sandcorp.kit.core.events.KitSubscriberCollector
import kr.co.sandcorp.kit.core.events.ProcessedEvent
import kr.co.sandcorp.kit.core.events.Subscriber
import kr.co.sandcorp.kit.core.events.SubscriberRegistry
import kr.co.sandcorp.kit.core.events.checkDeadline
import kr.co.sandcorp.kit.core.events.eventKey
import kr.co.sandcorp.kit.core.events.serializeEventKey
import kr.co.sandcorp.kit.core.ids.Ulid
import kr.co.sandcorp.kit.core.outbound.Limits
import kr.co.sandcorp.kit.core.outbound.testing.FakeNetwork
import jakarta.persistence.EntityManager
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.BeforeEach
import org.junit.jupiter.api.Test
import org.junit.jupiter.api.TestFactory
import org.junit.jupiter.api.assertThrows
import org.springframework.beans.factory.annotation.Autowired
import org.springframework.boot.data.jpa.test.autoconfigure.DataJpaTest
import org.springframework.context.annotation.AnnotationConfigApplicationContext
import org.springframework.transaction.PlatformTransactionManager
import org.springframework.transaction.annotation.Propagation
import org.springframework.transaction.annotation.Transactional
import org.springframework.transaction.support.TransactionTemplate
import java.time.Duration
import java.time.Instant

/** 구독 멱등 — 키 벡터·카탈로그·구독자 선언·배달(처리 표). 발행은 Outbox 워커(S05)가 얹는다. */
@DataJpaTest
@Transactional(propagation = Propagation.NOT_SUPPORTED)
class EventsTest {
    @Autowired
    lateinit var em: EntityManager

    @Autowired
    lateinit var transactions: PlatformTransactionManager

    private val t0 = Instant.parse("2026-03-02T09:00:00Z")

    private fun envelope(id: String = "e1", tenant: String? = "T1", source: String = "kit", at: Instant = t0, basis: DeadlineBasis = DeadlineBasis.OCCURRED_AT, received: Instant = at) =
        EventEnvelope(id, source, "sheets.import.committed", tenant, null, at, received, basis)

    private fun delivery() = EventDelivery(em, transactions)

    private fun rows(): Long = TransactionTemplate(transactions).execute { em.createQuery("select count(p) from ProcessedEvent p", Long::class.javaObjectType).singleResult }!!

    @BeforeEach
    fun clean() {
        TransactionTemplate(transactions).executeWithoutResult {
            em.createQuery("delete from ProcessedEvent").executeUpdate()
            listOf("T1", "T2").forEach { if (em.find(kr.co.sandcorp.kit.core.tenancy.Tenant::class.java, it) == null) em.persist(kr.co.sandcorp.kit.core.tenancy.Tenant(it, it, it)) }
        }
    }

    @TestFactory
    fun `멱등 키 벡터`() = Vectors.load("core/event-key.json").root["cases"].toList().map { case ->
        org.junit.jupiter.api.DynamicTest.dynamicTest(case["why"].asString()) {
            val input = case["input"]
            val tenant = input["tenant"].let { if (it.isNull) null else it.asString() }
            val args = listOf(input["source"].asString(), input["name"].asString(), input["group"].asString(), input["id"].asString())
            assertEquals(case["serialized"].asString(), serializeEventKey(tenant, args[0], args[1], args[2], args[3]))
            assertEquals(case["key"].asString(), eventKey(tenant, args[0], args[1], args[2], args[3]))
        }
    }

    @Test
    fun `카탈로그 — 키트 11개와 앱이 더한 이름`() {
        val catalog = EventCatalog()
        assertEquals(11, KIT_EVENTS.size)
        assertTrue("jobs.run.failed" in catalog)
        assertEquals("demo.student.welcomed", catalog.declare("demo.student.welcomed"))
        assertThrows<KitConfigError> { catalog.declare("demo.student.welcomed") }
        assertThrows<KitConfigError> { catalog.declare("Bad Name") }
        assertThrows<KitConfigError> { catalog.declare("two.parts") }
        assertThrows<KitConfigError> { catalog.requireKnown("no.such.event") }
    }

    class Welcome {
        val seen = mutableListOf<EventEnvelope>()

        @KitSubscriber("sheets.import.committed", "demo.welcome_students")
        fun on(event: EventEnvelope) {
            seen += event
        }
    }

    @Test
    fun `구독자 수집 — 선언은 빈 메서드이고 틀린 선언은 기동 실패`() {
        val context = AnnotationConfigApplicationContext().apply { register(Welcome::class.java); refresh() }
        context.use {
            val registry = SubscriberRegistry(EventCatalog())
            KitSubscriberCollector(it, registry).afterSingletonsInstantiated()
            val subscribers = registry.forEvent("sheets.import.committed")
            assertEquals(listOf("demo.welcome_students"), subscribers.map { s -> s.group })
            subscribers.single().invoke(envelope())
            assertEquals(1, it.getBean(Welcome::class.java).seen.size)
        }
        val registry = SubscriberRegistry(EventCatalog())
        val method = Welcome::class.java.getMethod("on", EventEnvelope::class.java)
        assertThrows<KitConfigError> { registry.register(Subscriber("no.such.event", "demo.g", Welcome(), method)) }
        assertThrows<KitConfigError> { registry.register(Subscriber("sheets.import.committed", "BadGroup", Welcome(), method)) }
        registry.register(Subscriber("sheets.import.committed", "demo.g", Welcome(), method))
        val other = Welcome::class.java.getMethod("toString")
        assertThrows<KitConfigError> { registry.register(Subscriber("sheets.import.committed", "demo.g", Welcome(), other)) }
    }

    @Test
    fun `첫 배달은 구독자를 한 번 부르고 기록한다`() {
        var calls = 0
        assertEquals(Result.DELIVERED, delivery().deliver(envelope(), "demo.g") { calls++ })
        assertEquals(1, calls)
        assertEquals(1, rows())
        assertTrue(delivery().processed(envelope(), "demo.g"))
    }

    @Test
    fun `같은 사건을 다시 배달하면 구독자 0번이고 다른 테넌트·출처·그룹은 각각 한 번`() {
        var calls = 0
        val delivery = delivery()
        delivery.deliver(envelope(), "demo.g") { calls++ }
        assertEquals(Result.ALREADY_PROCESSED, delivery.deliver(envelope(), "demo.g") { calls++ })
        assertEquals(1, calls)
        delivery.deliver(envelope(tenant = "T2"), "demo.g") { calls++ }
        delivery.deliver(envelope(source = "pg:acct1"), "demo.g") { calls++ }
        delivery.deliver(envelope(), "demo.other") { calls++ }
        delivery.deliver(envelope(tenant = null), "demo.g") { calls++ }
        assertEquals(5, calls)
        assertEquals(5, rows())
    }

    @Test
    fun `구독자 예외는 처리 표 행도 되돌리고 재시도에서 한 번 부른다`() {
        var calls = 0
        assertThrows<IllegalStateException> { delivery().deliver(envelope(), "demo.g") { calls++; error("boom") } }
        assertEquals(0, rows())
        assertEquals(Result.DELIVERED, delivery().deliver(envelope(), "demo.g") { calls++ })
        assertEquals(2, calls)
        assertEquals(1, rows())
    }

    @Test
    fun `배달 중 직접 효과는 설정 오류이고 처리 표 행도 되돌린다`() {
        val net = FakeNetwork(mapOf("api.example" to listOf("93.184.215.14")))
        net.reply("https://api.example/x")
        assertThrows<SubscriberSideEffect> { delivery().deliver(envelope(), "demo.g") { net.public(Limits.API).fetch("https://api.example/x") } }
        assertEquals(0, rows())
        assertEquals(emptyList<String>(), net.connections)
        net.public().fetch("https://api.example/x") // 배달 밖 같은 호출은 통과
        assertEquals(1, net.connections.size)
    }

    @Test
    fun `수신 기한 — 키트 사건은 occurred_at, 바깥 사건은 received_at, 경계 정각은 받는다`() {
        val now = t0.plus(Duration.ofDays(400))
        checkDeadline(envelope(at = t0), now) // 정각
        assertThrows<EventTooOld> { checkDeadline(envelope(at = t0.minusSeconds(1)), now) }
        // 바깥 사건: occurred_at 이 오래돼도 received_at 이 기한 안이면 받는다
        checkDeadline(envelope(at = t0.minus(Duration.ofDays(900)), basis = DeadlineBasis.RECEIVED_AT, received = now), now)
        assertThrows<EventTooOld> { checkDeadline(envelope(basis = DeadlineBasis.RECEIVED_AT, received = t0.minusSeconds(1)), now) }
        assertEquals("event_too_old", EventTooOld().code)
        KitClock.fixed(now.plusSeconds(1)) {
            assertThrows<EventTooOld> { delivery().deliver(envelope(at = t0), "demo.g") { error("호출되면 안 된다") } }
        }
    }

    @Test
    fun `ULID 는 26자 단조 증가다`() {
        val ids = List(50) { Ulid.next() }
        assertTrue(ids.all(Ulid::isValid))
        assertEquals(ids.sorted(), ids)
        assertEquals(50, ids.toSet().size)
    }
}
