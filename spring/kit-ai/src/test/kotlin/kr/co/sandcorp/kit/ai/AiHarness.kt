package kr.co.sandcorp.kit.ai

import jakarta.persistence.EntityManager
import kr.co.sandcorp.kit.audit.AuditRecorder
import kr.co.sandcorp.kit.core.clock.FixedClock
import kr.co.sandcorp.kit.core.clock.KitClock
import kr.co.sandcorp.kit.core.ext.AccountRef
import kr.co.sandcorp.kit.core.ext.KitProperties
import kr.co.sandcorp.kit.core.ext.KitRuntime
import kr.co.sandcorp.kit.core.ext.KitSlotResolver
import kr.co.sandcorp.kit.core.ext.KitTesting
import kr.co.sandcorp.kit.core.ext.SlotDenialRecorder
import kr.co.sandcorp.kit.core.ext.TenantBindings
import kr.co.sandcorp.kit.core.tenancy.Principal
import kr.co.sandcorp.kit.core.tenancy.PrincipalKind
import kr.co.sandcorp.kit.core.tenancy.TenantHolder
import kr.co.sandcorp.kit.core.tenancy.TenantRef
import kr.co.sandcorp.kit.core.tenancy.TenantRuntime
import kr.co.sandcorp.kit.core.tenancy.TenantService
import kr.co.sandcorp.kit.core.tenancy.Via
import org.junit.jupiter.api.AfterEach
import org.springframework.beans.factory.annotation.Autowired
import org.springframework.transaction.PlatformTransactionManager
import org.springframework.transaction.TransactionDefinition
import org.springframework.transaction.support.TransactionTemplate
import java.math.BigDecimal
import java.time.Instant

/** AI 시험의 공통 틀 — 사례마다 되돌리는 트랜잭션, 고정 시계, 테넌트, fake 제공자를 슬롯에 거는 길. */
abstract class AiHarness {
    @Autowired lateinit var em: EntityManager

    @Autowired lateinit var transactions: PlatformTransactionManager

    @Autowired lateinit var tenants: TenantService

    @Autowired lateinit var props: KitProperties

    @Autowired lateinit var audit: AuditRecorder

    protected val start: Instant = Instant.parse("2026-03-02T00:00:00Z")

    /** 한 사례의 세계. */
    inner class World(val clock: FixedClock) {
        var settings = AiSettings(
            routes = mapOf("summary.daily" to listOf("fake:small")),
            prices = mapOf("fake:small" to Price(BigDecimal(3), BigDecimal(15), BigDecimal("0.3"))),
        )
        val events = mutableListOf<String>()
        val resolver = KitSlotResolver(props, TenantHolder(), TenantBindings.NONE, SlotDenialRecorder.NONE)
        val ledger = AiLedger(em, transactions, { settings }) { name, id -> events += "$name:$id" }
        val prompts = Prompts(em, transactions)
        val service = AiService(ledger, prompts, resolver, { settings })
        val provider = FakeProvider(emptyMap(), AccountRef(AiSlots.NAME, "fake", "default", "default"))
        lateinit var tenant: TenantRef

        /** `fake` 제공자 하나를 슬롯에 건다(시험 전용 override). */
        fun use(vararg names: String = arrayOf("fake")): AutoCloseable = AiSlots.PROVIDER.override(names.associateWith { provider }, resolver)

        fun principal(vararg scopes: String, user: String = "u1"): Principal =
            Principal("kit:session", user, PrincipalKind.USER, Via.WEB, userId = user, tenantId = tenant.id, scopes = scopes.toSet(), display = user)

        fun advanceMs(ms: Long) {
            clock.at = clock.at.plusMillis(ms)
        }

        fun <T> inTenant(block: () -> T): T = TenantRuntime.with(tenant, block)

        fun flush() {
            em.flush()
            em.clear()
        }

        fun budget(month: String): AiBudget = em.createQuery("select b from AiBudget b where b.month = :m", AiBudget::class.java).setParameter("m", month).singleResult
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
    }

    @AfterEach
    fun cleanContext() = TenantRuntime.reset()
}
