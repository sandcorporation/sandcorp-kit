package kr.co.sandcorp.kit.core

import jakarta.persistence.EntityManager
import kr.co.sandcorp.kit.core.errors.InvalidArgs
import kr.co.sandcorp.kit.core.errors.KitConfigError
import kr.co.sandcorp.kit.core.errors.NotPermitted
import kr.co.sandcorp.kit.core.ext.TenantContext
import kr.co.sandcorp.kit.core.tenancy.Tenant
import kr.co.sandcorp.kit.core.ops.GLOBAL_SCOPE_KEY
import kr.co.sandcorp.kit.core.ops.KitOpsNotMigrated
import kr.co.sandcorp.kit.core.ops.OpsActor
import kr.co.sandcorp.kit.core.ops.OpsBool
import kr.co.sandcorp.kit.core.ops.OpsChoice
import kr.co.sandcorp.kit.core.ops.OpsDeclarations
import kr.co.sandcorp.kit.core.ops.OpsDecimal
import kr.co.sandcorp.kit.core.ops.OpsDuration
import kr.co.sandcorp.kit.core.ops.OpsInt
import kr.co.sandcorp.kit.core.ops.OpsScope
import kr.co.sandcorp.kit.core.ops.OpsSettingChange
import kr.co.sandcorp.kit.core.ops.OpsSettingsChanged
import kr.co.sandcorp.kit.core.ops.OpsSettingsRow
import kr.co.sandcorp.kit.core.ops.OpsSettingsService
import kr.co.sandcorp.kit.core.ops.OpsText
import kr.co.sandcorp.kit.core.ops.UnknownSetting
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.BeforeEach
import org.junit.jupiter.api.Test
import org.junit.jupiter.api.assertThrows
import org.springframework.beans.factory.annotation.Autowired
import org.springframework.boot.data.jpa.test.autoconfigure.DataJpaTest
import org.springframework.context.ApplicationEventPublisher
import org.springframework.transaction.PlatformTransactionManager
import org.springframework.transaction.annotation.Propagation
import org.springframework.transaction.annotation.Transactional
import org.springframework.transaction.support.TransactionTemplate
import java.math.BigDecimal
import java.time.Duration

/** 운영 설정 — 선언 규약·읽기 폴백·쓰기 원자성·이력·스냅숏. 새 도구라 벡터는 없다(규약: 호환 벡터 해당 없음). */
@DataJpaTest
@Transactional(propagation = Propagation.NOT_SUPPORTED)
class OpsSettingsTest {
    @Autowired
    lateinit var em: EntityManager

    @Autowired
    lateinit var transactions: PlatformTransactionManager

    private var tenant: String? = null
    private val published = mutableListOf<OpsSettingsChanged>()
    private val declarations = OpsDeclarations()
    private val cancelHours = declarations.declare("booking.cancel_hours", OpsInt(0, 72), 24L, OpsScope.TENANT, "취소 마감(시간)")
    private val feeRate = declarations.declare("payments.fee_rate", OpsDecimal(BigDecimal("0"), BigDecimal("10"), 2), BigDecimal("1.50"), OpsScope.GLOBAL, "수수료율")
    private val autoConfirm = declarations.declare("booking.auto_confirm", OpsBool(), false, OpsScope.TENANT, "자동 확정")
    private val window = declarations.declare("booking.window", OpsDuration(Duration.ofMinutes(1), Duration.ofDays(30)), Duration.ofDays(7), OpsScope.TENANT, "예약 창")

    private fun service() = OpsSettingsService(
        em, transactions, declarations, object : TenantContext {
            override fun currentSlug() = tenant

            override fun currentId() = tenant
        }, events = ApplicationEventPublisher { published += it as OpsSettingsChanged },
    )

    private fun tx(block: () -> Unit) = TransactionTemplate(transactions).executeWithoutResult { block() }

    @BeforeEach
    fun clean() {
        tenant = null
        published.clear()
        tx {
            em.createQuery("delete from OpsSettingChange").executeUpdate()
            em.createQuery("delete from OpsSettingsRow").executeUpdate()
            em.persist(OpsSettingsRow(null, GLOBAL_SCOPE_KEY, null, emptyMap(), 0))
            listOf("t1", "t2").forEach { if (em.find(Tenant::class.java, it) == null) em.persist(Tenant(it, it, it)) }
        }
    }

    private fun row(key: String) = TransactionTemplate(transactions).execute {
        em.createQuery("select r from OpsSettingsRow r where r.scopeKey = :k", OpsSettingsRow::class.java).setParameter("k", key).resultList.singleOrNull()
    }

    private fun history() = TransactionTemplate(transactions).execute { em.createQuery("select c from OpsSettingChange c order by c.name", OpsSettingChange::class.java).resultList }!!

    @Test
    fun `나쁜 선언은 설정 오류다`() {
        val d = OpsDeclarations()
        assertThrows<KitConfigError> { d.declare("NoModule", OpsBool(), true, OpsScope.GLOBAL, "x") }
        assertThrows<KitConfigError> { d.declare("one", OpsBool(), true, OpsScope.GLOBAL, "x") }
        for (secret in listOf("x.solapi_key", "x.api_token", "x.db.password", "x.secrets", "x.apikey")) {
            assertThrows<KitConfigError>(secret) { d.declare(secret, OpsText(10), "a", OpsScope.GLOBAL, "x") }
        }
        assertThrows<KitConfigError> { d.declare("x.hours", OpsInt(0, 10), 11L, OpsScope.GLOBAL, "기본값 범위 밖") }
        d.declare("x.ok", OpsChoice(listOf("a", "b")), "a", OpsScope.GLOBAL, "x")
        assertThrows<KitConfigError> { d.declare("x.ok", OpsBool(), true, OpsScope.GLOBAL, "겹침") }
    }

    @Test
    fun `읽기는 테넌트 행 다음 전역 행 다음 선언 기본값이다`() {
        val ops = service()
        assertEquals(24L, ops.get(cancelHours))
        OpsActor.cli().let { ops.update(it, mapOf("booking.cancel_hours" to 48), null, "전역") }
        assertEquals(48L, ops.get(cancelHours))
        tenant = "t1"
        ops.update(OpsActor.cli(), mapOf("booking.cancel_hours" to 12), "t1", "테넌트")
        assertEquals(12L, ops.get(cancelHours))
        assertEquals("tenant", ops.resolve(cancelHours).source)
        tenant = "t2"
        assertEquals(48L, ops.get(cancelHours)) // 다른 테넌트는 전역 값
        assertEquals("global", ops.resolve(cancelHours).source)
        assertEquals(BigDecimal("1.50"), ops.get(feeRate))
        assertEquals("default", ops.resolve(feeRate).source)
    }

    @Test
    fun `저장 값이 지금 선언 밖이면 다음 단계로 넘어간다`() {
        tx { em.createQuery("select r from OpsSettingsRow r", OpsSettingsRow::class.java).singleResult.values = mapOf("booking.cancel_hours" to 999) }
        assertEquals(24L, service().get(cancelHours))
    }

    @Test
    fun `쓰기는 바뀐 이름만 버전을 올리고 이력을 남기며 신호를 한 번 낸다`() {
        val ops = service()
        ops.update(OpsActor.cli(), mapOf("booking.cancel_hours" to 6, "booking.auto_confirm" to true, "booking.window" to 3600), "t1", "정책 변경")
        val t1 = row("t1")!!
        assertEquals(1, t1.version)
        assertEquals(mapOf<String, Any?>("booking.cancel_hours" to 6, "booking.auto_confirm" to true, "booking.window" to 3600), t1.values.mapValues { (it.value as? Number)?.toInt() ?: it.value })
        val rows = history()
        assertEquals(listOf("booking.auto_confirm", "booking.cancel_hours", "booking.window"), rows.map { it.name })
        assertEquals(listOf("cli", "cli", "cli"), rows.map { it.via })
        assertEquals(listOf("정책 변경"), rows.map { it.reason }.distinct())
        assertEquals("cli:kit_ops", rows.first().actorSub)
        assertEquals(1, published.size)
        assertEquals("t1", published.single().tenantId)
        // 같은 값을 다시 쓰면 아무것도 쓰지 않는다
        ops.update(OpsActor.cli(), mapOf("booking.cancel_hours" to 6), "t1", "같은 값")
        assertEquals(1, row("t1")!!.version)
        assertEquals(3, history().size)
        assertEquals(1, published.size)
        tenant = "t1"
        assertEquals(Duration.ofHours(1), ops.get(window))
    }

    @Test
    fun `하나라도 틀리면 아무것도 바꾸지 않는다`() {
        val ops = service()
        assertThrows<UnknownSetting> { ops.update(OpsActor.cli(), mapOf("booking.cancel_hours" to 6, "no.such_name" to 1), "t1", "x") }
        val range = assertThrows<InvalidArgs> { ops.update(OpsActor.cli(), mapOf("booking.cancel_hours" to 6, "booking.auto_confirm" to "yes"), "t1", "x") }
        assertEquals(mapOf("booking.auto_confirm" to listOf("invalid_type")), range.fields)
        val outOfRange = assertThrows<InvalidArgs> { ops.update(OpsActor.cli(), mapOf("booking.cancel_hours" to 500), "t1", "x") }
        assertEquals(mapOf("booking.cancel_hours" to listOf("out_of_range")), outOfRange.fields)
        val globalOnly = assertThrows<InvalidArgs> { ops.update(OpsActor.cli(), mapOf("payments.fee_rate" to "2.00"), "t1", "x") }
        assertEquals(mapOf("payments.fee_rate" to listOf("global_only")), globalOnly.fields)
        assertThrows<InvalidArgs> { ops.update(OpsActor.cli(), mapOf("payments.fee_rate" to "1.234"), null, "자릿수 넘침") }
        assertThrows<InvalidArgs> { ops.update(OpsActor.cli(), emptyMap(), null, "빈 값") }
        assertEquals(null, row("t1"))
        assertEquals(0, history().size)
    }

    @Test
    fun `표지 없는 주체는 거부된다`() {
        val ops = service()
        for (actor in listOf(OpsActor("u1", "user", "web"), OpsActor("ai", "ai", "api"), OpsActor("x", "system", "cli", trusted = false))) {
            assertThrows<NotPermitted> { ops.update(actor, mapOf("booking.cancel_hours" to 6), "t1", "x") }
        }
        assertEquals(0, history().size)
    }

    @Test
    fun `전역 행이 없으면 쓰기는 ops_not_migrated 다`() {
        tx { em.createQuery("delete from OpsSettingsRow").executeUpdate() }
        val error = assertThrows<KitOpsNotMigrated> { service().update(OpsActor.cli(), mapOf("booking.cancel_hours" to 6), null, "x") }
        assertEquals("ops_not_migrated", error.code)
        assertEquals(24L, service().get(cancelHours)) // 읽기는 기본값
    }

    @Test
    fun `범위 안 읽기는 스냅숏이고 쓰기가 범위 전체를 DB 읽기로 돌린다`() {
        val ops = service()
        ops.update(OpsActor.cli(), mapOf("booking.cancel_hours" to 10), null, "전역")
        ops.scope {
            assertEquals(10L, ops.get(cancelHours))
            // 범위 밖 경로(직접 쓰기)로 바뀐 값은 범위 안에서 보이지 않는다
            tx { em.createQuery("select r from OpsSettingsRow r", OpsSettingsRow::class.java).singleResult.values = mapOf("booking.cancel_hours" to 20) }
            assertEquals(10L, ops.get(cancelHours))
            ops.scope {
                ops.update(OpsActor.cli(), mapOf("booking.cancel_hours" to 30), null, "전역 바꿈")
                assertEquals(30L, ops.get(cancelHours))
            }
            assertEquals(30L, ops.get(cancelHours)) // 바깥 범위도 DB 읽기로
        }
        assertEquals(30L, ops.get(cancelHours))
    }
}
