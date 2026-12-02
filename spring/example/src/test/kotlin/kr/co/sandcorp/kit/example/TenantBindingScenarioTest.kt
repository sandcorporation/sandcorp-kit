package kr.co.sandcorp.kit.example

import kr.co.sandcorp.kit.core.errors.AccountNotAllowed
import kr.co.sandcorp.kit.core.ext.AccountConfig
import kr.co.sandcorp.kit.core.ext.AccountRef
import kr.co.sandcorp.kit.core.ext.AdapterSpec
import kr.co.sandcorp.kit.core.ext.Cardinality
import kr.co.sandcorp.kit.core.ext.KitAdapter
import kr.co.sandcorp.kit.core.ext.KitProperties
import kr.co.sandcorp.kit.core.ext.KitSlot
import kr.co.sandcorp.kit.core.ext.KitSlotResolver
import kr.co.sandcorp.kit.core.ext.KitTesting
import kr.co.sandcorp.kit.core.ext.SlotBindings
import kr.co.sandcorp.kit.core.tenancy.TenantRef
import kr.co.sandcorp.kit.core.tenancy.TenantRuntime
import kr.co.sandcorp.kit.core.tenancy.TenantService
import org.junit.jupiter.api.AfterEach
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertThrows
import org.junit.jupiter.api.BeforeEach
import org.junit.jupiter.api.Test
import org.springframework.beans.factory.annotation.Autowired
import org.springframework.boot.test.context.SpringBootTest
import org.springframework.jdbc.core.JdbcTemplate

interface Courier {
    fun send(text: String): String
}

@AdapterSpec(fake = true, name = "fake")
class FakeCourier(options: Map<String, Any?>, account: AccountRef) : KitAdapter(options, account), Courier {
    override fun send(text: String): String = "${account.id}:$text"
}

/**
 * 테넌트 바인딩 시나리오 — 학원마다 다른 발신 계정. 관리 길(`bind`)이 감사 `core.slot_binding.changed` 를 남기고,
 * 다른 학원 전용 계정을 바인딩하면 거부되어 보안 기록 `core.slot.denied` 가 남는다.
 */
@SpringBootTest(properties = ["sandcorp.kit.testing=true"])
class TenantBindingScenarioTest {
    @Autowired lateinit var bindings: SlotBindings

    @Autowired lateinit var resolver: KitSlotResolver

    @Autowired lateinit var tenants: TenantService

    @Autowired lateinit var props: KitProperties

    @Autowired lateinit var jdbc: JdbcTemplate

    private lateinit var first: TenantRef
    private lateinit var second: TenantRef
    private val slotName = "example.courier"

    @BeforeEach
    fun seed() {
        clean()
        first = tenants.create("bind-first").ref()
        second = tenants.create("bind-second").ref()
        props.adapters = mapOf(
            slotName to mapOf(
                "fake" to mapOf(
                    "first" to AccountConfig(id = "fake-first", tenants = listOf("bind-first")),
                    "second" to AccountConfig(id = "fake-second", tenants = listOf("bind-second")),
                ),
            ),
        )
    }

    @AfterEach
    fun clean() {
        TenantRuntime.reset()
        props.adapters = emptyMap()
        jdbc.update("delete from kit_core_slotbinding")
        jdbc.update("delete from kit_audit_event where action in ('core.slot_binding.changed', 'core.slot.denied')")
        jdbc.update("delete from kit_core_tenant where slug in ('bind-first','bind-second')")
    }

    private fun slot() = KitSlot(
        slotName, Courier::class.java, fake = "fake", adapters = mapOf("fake" to FakeCourier::class.java.name),
        cardinality = Cardinality.KEYED, keys = listOf("main"), perTenant = true,
    )

    @Test
    fun `학원마다 자기 계정으로 보내고 변경은 감사에 남는다`() = KitTesting.isolated {
        KitTesting.unsealed {
            val courier = slot()
            bindings.bind(first, slotName, "main", "fake", "first")
            bindings.bind(second, slotName, "main", "fake", "second", via = "admin")
            fun sent(tenant: TenantRef) = TenantRuntime.with(tenant) { resolver.resolve(courier, "main").send("hi") }
            assertEquals("fake-first:hi", sent(first))
            assertEquals("fake-second:hi", sent(second))
            val changes = jdbc.queryForList("select tenant_id, meta from kit_audit_event where action = 'core.slot_binding.changed' and kind = 'change' order by id")
            assertEquals(listOf(first.id, second.id), changes.map { it["tenant_id"] })
        }
    }

    @Test
    fun `다른 학원 전용 계정은 바인딩할 수 없고 보안 기록이 남는다`() = KitTesting.isolated {
        KitTesting.unsealed {
            slot()
            assertThrows(AccountNotAllowed::class.java) { bindings.bind(first, slotName, "main", "fake", "second") }
            assertEquals(0, jdbc.queryForObject("select count(*) from kit_core_slotbinding", Long::class.java))
            val denied = jdbc.queryForList("select tenant_id, result from kit_audit_event where action = 'core.slot.denied' and kind = 'security'")
            assertEquals(1, denied.size)
            assertEquals(first.id, denied.single()["tenant_id"])
        }
    }
}
