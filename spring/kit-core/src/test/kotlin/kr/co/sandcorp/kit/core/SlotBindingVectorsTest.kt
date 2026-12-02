package kr.co.sandcorp.kit.core

import jakarta.persistence.EntityManager
import kr.co.sandcorp.kit.conformance.VectorCase
import kr.co.sandcorp.kit.conformance.Vectors
import kr.co.sandcorp.kit.core.errors.KitException
import kr.co.sandcorp.kit.core.ext.AccountConfig
import kr.co.sandcorp.kit.core.ext.AccountRef
import kr.co.sandcorp.kit.core.ext.Cardinality
import kr.co.sandcorp.kit.core.ext.KitAdapter
import kr.co.sandcorp.kit.core.ext.KitProperties
import kr.co.sandcorp.kit.core.ext.KitRuntime
import kr.co.sandcorp.kit.core.ext.KitSlot
import kr.co.sandcorp.kit.core.ext.KitSlotResolver
import kr.co.sandcorp.kit.core.ext.KitTesting
import kr.co.sandcorp.kit.core.ext.SlotBinding
import kr.co.sandcorp.kit.core.ext.SlotBindings
import kr.co.sandcorp.kit.core.ext.SlotDenialRecorder
import kr.co.sandcorp.kit.core.tenancy.Tenant
import kr.co.sandcorp.kit.core.tenancy.TenantHolder
import kr.co.sandcorp.kit.core.tenancy.TenantRuntime
import kr.co.sandcorp.kit.core.tenancy.TenantService
import org.junit.jupiter.api.AfterEach
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertFalse
import org.junit.jupiter.api.Assertions.assertNull
import java.time.Instant
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.BeforeEach
import org.junit.jupiter.api.Test
import org.junit.jupiter.api.TestFactory
import org.springframework.beans.factory.annotation.Autowired
import org.springframework.boot.data.jpa.test.autoconfigure.DataJpaTest
import org.springframework.transaction.PlatformTransactionManager
import org.springframework.transaction.annotation.Propagation
import org.springframework.transaction.annotation.Transactional
import org.springframework.transaction.support.TransactionTemplate
import tools.jackson.databind.JsonNode
import java.util.concurrent.CopyOnWriteArrayList

/** `core/ext/bindings.json` — 테넌트 바인딩 저장(`bind`)·해석(`resolve`)·기록 해석(`resolveRecorded`). */
@DataJpaTest
@Transactional(propagation = Propagation.NOT_SUPPORTED)
class SlotBindingVectorsTest {
    @Autowired
    lateinit var em: EntityManager

    @Autowired
    lateinit var transactions: PlatformTransactionManager

    @Autowired
    lateinit var props: KitProperties

    @Autowired
    lateinit var tenants: TenantService

    private val vector = Vectors.load("core/ext/bindings.json")
    private val denied = CopyOnWriteArrayList<String>()

    @BeforeEach
    fun on() {
        KitRuntime.testing = true
        KitRuntime.seal()
    }

    @AfterEach
    fun off() {
        KitRuntime.reset()
        TenantRuntime.reset()
        props.tenancy = "single"
        props.demoMode = false
        props.slots = emptyMap()
        props.adapters = emptyMap()
    }

    private fun strings(node: JsonNode?): List<String> = (node as Iterable<JsonNode>?)?.map { it.asString() }.orEmpty()

    private fun channel() = KitSlot(
        SLOT,
        Box::class.java,
        fake = "fake",
        adapters = mapOf("smtp" to "${SlotBindingVectorsTest::class.java.packageName}.PlainBox", "fake" to "${SlotBindingVectorsTest::class.java.packageName}.FakeBox"),
        cardinality = Cardinality.KEYED,
        keys = listOf("email", "sms", "lms", "alimtalk"),
        capabilities = listOf("lookup"),
        perTenant = true,
    )

    private fun configure(case: VectorCase) {
        props.tenancy = "multi"
        props.demoMode = case["demo_mode"]?.asBoolean() ?: false
        props.slots = mapOf(SLOT to Vectors.plain(Vectors.MAPPER.valueToTree(listOf("email", "sms", "lms", "alimtalk").associateWith { "fake" })))
        props.adapters = mapOf(
            SLOT to vector.fixtures["adapters"][SLOT].properties().associate { (adapter, aliases) ->
                adapter to aliases.properties().associate { (alias, entry) ->
                    alias to AccountConfig(
                        id = entry["ID"].asString(),
                        tenants = if (entry["TENANTS"].isString) entry["TENANTS"].asString() else strings(entry["TENANTS"]),
                    )
                }
            },
        )
    }

    private fun reset(): Map<String, Tenant> {
        TransactionTemplate(transactions).executeWithoutResult {
            em.createNativeQuery("delete from kit_core_slotbinding").executeUpdate()
            em.createQuery("delete from Tenant where slug in ('hanbit','saessak')").executeUpdate()
        }
        return listOf("hanbit", "saessak").associateWith { tenants.create(it) }
    }

    private class Wired(val bindings: SlotBindings, val resolver: KitSlotResolver)

    private fun wire(): Wired {
        lateinit var resolver: KitSlotResolver
        val bindings = SlotBindings(em, transactions, props) { resolver }
        resolver = KitSlotResolver(props, TenantHolder(), bindings, SlotDenialRecorder { reason, _, _, entrance -> denied += "$reason/$entrance" })
        return Wired(bindings, resolver)
    }

    private fun count(tenant: Tenant): Long =
        (em.createNativeQuery("select count(*) from kit_core_slotbinding where tenant_id = :t").setParameter("t", tenant.id).singleResult as Number).toLong()

    @TestFactory
    fun `테넌트 바인딩 벡터`() = vector.tests(setOf("bind", "row", "resolve", "recorded", "demo_mode")) { case ->
        denied.clear()
        KitTesting.isolated {
            KitTesting.unsealed {
                val slot = channel()
                val byName = reset()
                configure(case)
                run(case, slot, byName, wire())
            }
        }
    }

    private fun run(case: VectorCase, slot: KitSlot<Box>, byName: Map<String, Tenant>, wired: Wired) {
        val expect = case.expect
        case["row"]?.let { row ->
            // 경계 없이 표에 직접 쓴 행 — 관리 화면·SQL 이 만들 수 있는 모양.
            TenantRuntime.with(byName.getValue(row["tenant"].asString()).ref()) {
                TransactionTemplate(transactions).executeWithoutResult {
                    em.persist(SlotBinding(slot = SLOT, key = row["key"].asString(), adapter = row["adapter"].asString(), account = row["account"].asString(), updatedAt = Instant.now()))
                }
            }
        }
        case["bind"]?.let { b ->
            val raised = runCatching { wired.bindings.bind(byName.getValue(b["tenant"].asString()).ref(), SLOT, b["key"].asString(), b["adapter"].asString(), b["account"].asString()) }.exceptionOrNull()
            if (expect.has("error")) {
                val error = checkNotNull(raised) { "오류가 나지 않았다" } as KitException
                assertEquals(expect["error"].asString(), error.code)
                assertEquals(expect["status"].asInt(), error.status)
                assertEquals(expect["fields"]?.let { Vectors.plain(it) } ?: error.fields, error.fields)
                assertEquals(expect["security"]?.asBoolean() ?: false, denied.isNotEmpty())
                return
            }
            raised?.let { throw it }
        }
        val account = runCatching {
            val r = case["resolve"]
            if (r != null) {
                val key = r["key"].asString()
                val slug = r["tenant"]?.takeIf { !it.isNull }?.asString()
                val (id, source) = if (slug == null) found(slot, wired.resolver, key) else TenantRuntime.with(byName.getValue(slug).ref()) { found(slot, wired.resolver, key) }
                if (!expect.has("error")) assertEquals(expect["source"].asString(), source)
                id
            } else {
                val rec = case["recorded"]!!
                (wired.resolver.resolveRecorded(slot, rec["key"].asString(), rec["tenant"].asString(), rec["adapter"].asString(), rec["account_id"].asString()) as KitAdapter).account.id
            }
        }
        if (expect.has("error")) {
            val raised = checkNotNull(account.exceptionOrNull()) { "오류가 나지 않았다" }
            assertEquals(expect["error"].asString(), raised.javaClass.simpleName)
            return
        }
        assertEquals(expect["account_id"].asString(), account.getOrThrow())
    }

    private fun found(slot: KitSlot<Box>, resolver: KitSlotResolver, key: String): Pair<String, String> {
        val instance = resolver.resolve(slot, key) as KitAdapter
        return instance.account.id to resolver.describe(slot, key).source.wire
    }

    // --- 벡터 밖: 행의 변화·격리 ---

    private fun ready(): Triple<KitSlot<Box>, Map<String, Tenant>, Wired> {
        val slot = channel()
        val byName = reset()
        configure(vector.cases.first { it.name == "bind_own_account" })
        return Triple(slot, byName, wire())
    }

    @Test
    fun `같은 키에 다시 바인딩하면 행이 바뀌고 지우면 설정으로 떨어진다`() = KitTesting.isolated {
        KitTesting.unsealed {
            val (slot, byName, wired) = ready()
            val hanbit = byName.getValue("hanbit")
            wired.bindings.bind(hanbit.ref(), SLOT, "email", "fake", "a1")
            wired.bindings.bind(hanbit.ref(), SLOT, "email", "fake", "a2")
            assertEquals(1, count(hanbit))
            TenantRuntime.with(hanbit.ref()) { assertEquals("fake-a2", (wired.resolver.resolve(slot, "email") as KitAdapter).account.id) }
            assertTrue(wired.bindings.unbind(hanbit.ref(), SLOT, "email"))
            assertFalse(wired.bindings.unbind(hanbit.ref(), SLOT, "email"))
            TenantRuntime.with(hanbit.ref()) { assertEquals("settings", wired.resolver.describe(slot, "email").source.wire) }
        }
    }

    @Test
    fun `다른 테넌트의 바인딩은 보이지 않는다`() = KitTesting.isolated {
        KitTesting.unsealed {
            val (slot, byName, wired) = ready()
            wired.bindings.bind(byName.getValue("hanbit").ref(), SLOT, "email", "fake", "a1")
            TenantRuntime.with(byName.getValue("saessak").ref()) {
                assertEquals("settings", wired.resolver.describe(slot, "email").source.wire)
                assertNull(wired.bindings.find(SLOT, "email", "saessak"))
            }
        }
    }

    @Test
    fun `단일 테넌트에서 바인딩하면 설정 오류다`() = KitTesting.isolated {
        KitTesting.unsealed {
            val (_, byName, wired) = ready()
            props.tenancy = "single"
            val raised = runCatching { wired.bindings.bind(byName.getValue("hanbit").ref(), SLOT, "email", "fake", "default") }.exceptionOrNull()
            assertEquals("SingleTenantBinding", checkNotNull(raised).javaClass.simpleName)
        }
    }

    companion object {
        const val SLOT = "notify.channel"
    }
}
