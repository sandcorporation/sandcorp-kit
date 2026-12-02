package kr.co.sandcorp.kit.notify

import jakarta.persistence.EntityManager
import kr.co.sandcorp.kit.audit.AuditRecorder
import kr.co.sandcorp.kit.core.clock.FixedClock
import kr.co.sandcorp.kit.core.clock.KitClock
import kr.co.sandcorp.kit.core.ext.AccountRef
import kr.co.sandcorp.kit.core.ext.KitProperties
import kr.co.sandcorp.kit.core.ext.KitRuntime
import kr.co.sandcorp.kit.core.ext.KitSlotResolver
import kr.co.sandcorp.kit.core.ext.SlotDenialRecorder
import kr.co.sandcorp.kit.core.ext.TenantBindings
import kr.co.sandcorp.kit.core.ext.KitTesting
import kr.co.sandcorp.kit.core.outbox.Outbox
import kr.co.sandcorp.kit.core.outbox.OutboxHandlers
import kr.co.sandcorp.kit.core.outbox.OutboxService
import kr.co.sandcorp.kit.core.outbox.OutboxWorker
import kr.co.sandcorp.kit.core.tenancy.TenantHolder
import kr.co.sandcorp.kit.core.tenancy.TenantRef
import kr.co.sandcorp.kit.core.tenancy.TenantRuntime
import kr.co.sandcorp.kit.core.tenancy.TenantService
import org.junit.jupiter.api.AfterEach
import org.springframework.beans.factory.annotation.Autowired
import org.springframework.transaction.PlatformTransactionManager
import org.springframework.transaction.TransactionDefinition
import org.springframework.transaction.support.TransactionTemplate
import java.time.Instant

/** 알림 시험의 공통 틀 — 사례마다 되돌리는 트랜잭션, 고정 시계, fake 채널을 슬롯에 거는 길. */
abstract class NotifyHarness {
    @Autowired lateinit var em: EntityManager

    @Autowired lateinit var transactions: PlatformTransactionManager

    @Autowired lateinit var tenants: TenantService

    @Autowired lateinit var props: KitProperties

    @Autowired lateinit var audit: AuditRecorder

    @org.junit.jupiter.api.BeforeEach
    fun sealWebhookSecrets() {
        NotifyRuntime.seal = kr.co.sandcorp.kit.core.crypto.FernetSeal("notify-test-key-encryption-key")
    }

    protected val start: Instant = Instant.parse("2026-03-02T00:00:00Z")

    /** 한 사례의 세계. */
    inner class World(val clock: FixedClock) {
        val handlers = OutboxHandlers()
        val outbox = OutboxService(em, handlers, transactions)
        val service = NotifyService(em, outbox, NotifySettings(adOptOut = "무료수신거부 0800000000"))
        val events = mutableListOf<String>()
        val resolver = KitSlotResolver(props, TenantHolder(), TenantBindings.NONE, SlotDenialRecorder.NONE)
        val delivery = NotifyDelivery(em, transactions, outbox, service, resolver) { name, id -> events += "$name:$id" }
        val worker: OutboxWorker
        val slot = NotifySlots.CHANNEL
        lateinit var tenant: TenantRef

        init {
            handlers.register(SEND_TOPIC, delivery.sendHandler)
            handlers.register(STATUS_TOPIC, delivery.statusHandler)
            worker = OutboxWorker(em, transactions, handlers, tenants, propagation = org.springframework.transaction.TransactionDefinition.PROPAGATION_REQUIRED)
        }

        fun advanceMs(ms: Long) {
            clock.at = clock.at.plusMillis(ms)
        }

        fun fake(): FakeChannel = FakeChannel(emptyMap(), AccountRef(slot.name, "fake", "default", "default")).also { it.numbered = true }

        /** 채널 종류마다 같은 fake 인스턴스를 건다. */
        fun use(channel: FakeChannel, vararg keys: String): AutoCloseable = slot.override(keys.ifEmpty { ChannelKind.ALL.toTypedArray() }.associateWith { channel }, resolver)

        fun template(key: String, channel: String, body: String, subject: String = "", purpose: String = Purpose.INFO, fallback: String = "", approved: Boolean = true): Template =
            Template(key = key, channel = channel, subject = subject, body = body, purpose = purpose, fallbackTemplate = fallback, kakaoTemplateCode = if (channel == ChannelKind.ALIMTALK) "T1" else "", kakaoStatus = if (approved) KakaoStatus.APPROVED else KakaoStatus.PENDING)
                .also { em.persist(it) }

        fun <T> inTenant(block: () -> T): T = TenantRuntime.with(tenant, block)

        fun message(id: Long?): Message = em.createQuery("select m from Message m where m.id = :id", Message::class.java).setParameter("id", id).singleResult

        fun flush() {
            em.flush()
            em.clear()
        }

        fun row(messageId: Long?): Outbox =
            em.createQuery("select o from Outbox o where o.topic = :t and o.idempotencyKey = :k", Outbox::class.java).setParameter("t", SEND_TOPIC).setParameter("k", "message:$messageId").singleResult
    }

    /** 사례마다 새 세계 — 되돌리는 새 트랜잭션 안에서 시계를 멈추고 테넌트 하나를 만든다. */
    protected fun <T> world(block: World.() -> T): T = TransactionTemplate(transactions).apply { propagationBehavior = TransactionDefinition.PROPAGATION_REQUIRES_NEW }.execute { status ->
        status.setRollbackOnly()
        KitRuntime.testing = true
        TenantRuntime.multi = true
        KitClock.fixed(start) { clock ->
            KitTesting.unsealed {
                val world = World(clock)
                world.tenant = tenants.create("hanbit-${System.nanoTime()}", "한빛").ref()
                TenantRuntime.with(world.tenant) { world.block() }
            }
        }
    }!!

    @AfterEach
    fun cleanContext() = TenantRuntime.reset()
}
