package kr.co.sandcorp.kit.example

import jakarta.persistence.EntityManager
import kr.co.sandcorp.kit.audit.AuditContexts
import kr.co.sandcorp.kit.audit.AuditVerifier
import kr.co.sandcorp.kit.core.tenancy.Membership
import kr.co.sandcorp.kit.core.tenancy.Principal
import kr.co.sandcorp.kit.core.tenancy.PrincipalKind
import kr.co.sandcorp.kit.core.tenancy.TenantRef
import kr.co.sandcorp.kit.core.tenancy.TenantRuntime
import kr.co.sandcorp.kit.core.tenancy.TenantService
import kr.co.sandcorp.kit.core.tenancy.Via
import kr.co.sandcorp.kit.example.booking.Booking
import kr.co.sandcorp.kit.example.booking.Course
import kr.co.sandcorp.kit.example.booking.Student
import kr.co.sandcorp.kit.perm.Role
import kr.co.sandcorp.kit.perm.RoleAssignment
import org.junit.jupiter.api.AfterEach
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertNull
import org.junit.jupiter.api.BeforeEach
import org.junit.jupiter.api.Test
import org.springframework.beans.factory.annotation.Autowired
import org.springframework.boot.test.context.SpringBootTest
import org.springframework.boot.webmvc.test.autoconfigure.AutoConfigureMockMvc
import org.springframework.http.MediaType
import org.springframework.jdbc.core.JdbcTemplate
import org.springframework.test.web.servlet.MockMvc
import org.springframework.test.web.servlet.ResultActions
import org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get
import org.springframework.test.web.servlet.request.MockMvcRequestBuilders.patch
import org.springframework.test.web.servlet.result.MockMvcResultMatchers.header
import org.springframework.test.web.servlet.result.MockMvcResultMatchers.jsonPath
import org.springframework.test.web.servlet.result.MockMvcResultMatchers.status
import org.springframework.transaction.PlatformTransactionManager
import org.springframework.transaction.support.TransactionTemplate
import tools.jackson.databind.json.JsonMapper

/**
 * S02 시나리오(`spec/openapi/audit.yaml` 의 데모) — 담당 강사가 자기 수업 예약을 고치면 `GET /kit/audit/booking/<id>/` 타임라인에 남고,
 * 담당이 아닌 강사·확정 스코프가 없는 요청은 거부되어 보안 기록이 남는다. 업무가 롤백돼도 보안 기록은 남는다.
 */
@SpringBootTest
@AutoConfigureMockMvc
class BookingScenarioTest {
    @Autowired lateinit var mvc: MockMvc

    @Autowired lateinit var em: EntityManager

    @Autowired lateinit var transactions: PlatformTransactionManager

    @Autowired lateinit var tenants: TenantService

    @Autowired lateinit var jdbc: JdbcTemplate

    @Autowired lateinit var verifier: AuditVerifier

    private lateinit var hanbit: TenantRef
    private var bookingId = 0L
    private val mapper = JsonMapper.builder().build()

    private fun tx(block: () -> Unit) = TransactionTemplate(transactions).executeWithoutResult { block() }

    @BeforeEach
    fun seed() {
        listOf(
            "kit_audit_event", "kit_audit_chain_head", "booking_booking", "booking_student", "booking_course", "kit_perm_roleassignment", "kit_core_membership",
        ).forEach { jdbc.update("delete from $it") }
        jdbc.update("delete from kit_perm_role where tenant_id is not null")
        jdbc.update("delete from kit_core_tenant where slug in ('hanbit','byeol')")
        hanbit = tenants.create("hanbit", "한빛 수학학원").ref()
        val byeol = tenants.create("byeol", "별 수학학원").ref()
        val teacher = member(hanbit, "teacher", "staff")
        member(hanbit, "other", "staff")
        member(hanbit, "manager", "admin")
        member(hanbit, "reader", "viewer")
        member(byeol, "outsider", "staff")
        TenantRuntime.with(hanbit) {
            AuditContexts.with(Principal("kit:session", "teacher", PrincipalKind.USER, Via.WEB, userId = "teacher", tenantId = hanbit.id, display = "teacher")) {
                tx {
                    val course = Course(name = "수학 1반", instructor = em.find(Membership::class.java, teacher)).also { em.persist(it) }
                    val student = Student(name = "가상 학생 김", phone = "010-0000-1234").also { em.persist(it) }
                    bookingId = Booking(course = course, student = student).also { em.persist(it) }.id!!
                }
            }
        }
    }

    @AfterEach
    fun reset() = TenantRuntime.reset()

    private fun member(tenant: TenantRef, user: String, vararg roles: String): Long {
        val membership = tenants.addMembership(tenant.id, user)
        for (key in roles) {
            tx {
                val role = em.createQuery("select r from Role r where r.key = :k and r.tenantId is null", Role::class.java).setParameter("k", key).singleResult
                em.persist(RoleAssignment(null, membership.id!!, role.id!!, null, kr.co.sandcorp.kit.core.clock.KitClock.now()))
            }
        }
        return membership.id!!
    }

    private fun edit(user: String, body: String, requestId: String, tenant: String = "hanbit"): ResultActions =
        mvc.perform(patch("/api/bookings/$bookingId").header("X-Demo-User", user).header("X-Tenant", tenant).header("X-Request-ID", requestId).contentType(MediaType.APPLICATION_JSON).content(body))

    private fun timeline(user: String?, tenant: String = "hanbit", type: String = "booking"): ResultActions {
        val request = get("/kit/audit/$type/$bookingId/").header("X-Tenant", tenant)
        return mvc.perform(if (user != null) request.header("X-Demo-User", user) else request)
    }

    @Suppress("UNCHECKED_CAST")
    private fun items(user: String = "manager"): List<Map<String, Any?>> =
        (mapper.readValue(timeline(user).andExpect(status().isOk).andReturn().response.contentAsString, Map::class.java)["items"] as List<Map<String, Any?>>)

    private fun security(requestId: String) = jdbc.queryForList("select * from kit_audit_event where kind = 'security' and request_id = ?", requestId)

    @Test
    fun `담당 강사가 예약을 고치면 타임라인에 남는다`() {
        edit("teacher", """{"memo":"창가 자리"}""", "req-edit").andExpect(status().isOk).andExpect(header().string("X-Request-ID", "req-edit"))
        val items = items()
        assertEquals(listOf("booking.created", "booking.updated"), items.map { it["action"] })
        assertEquals(mapOf("memo" to listOf("", "창가 자리")), items[1]["changes"])
        assertEquals("teacher", (items[1]["actor"] as Map<*, *>)["display"])
        assertEquals("user", (items[1]["actor"] as Map<*, *>)["kind"])
        assertEquals("web", items[1]["via"])
        assertEquals("req-edit", jdbc.queryForObject("select request_id from kit_audit_event where action = 'booking.updated'", String::class.java))
    }

    @Test
    fun `확정 스코프 없이 확정하면 403 이고 같이 보낸 메모도 롤백되고 거부는 보안 기록에 남는다`() {
        edit("teacher", """{"memo":"확정 부탁","status":"confirmed"}""", "req-deny").andExpect(status().isForbidden).andExpect(jsonPath("$.error").value("insufficient_scope"))
        val booking = TransactionTemplate(transactions).execute { em.find(Booking::class.java, bookingId).let { it.memo to it.status } }
        assertEquals("" to "requested", booking)
        assertEquals(listOf("booking.created"), items().map { it["action"] })
        val rows = jdbc.queryForList("select * from kit_audit_event where request_id = 'req-deny'")
        assertEquals(1, rows.size, "서비스의 거부와 응답 때의 기록이 합쳐져 1건")
        val denied = rows.single()
        assertEquals(listOf("security", "booking.confirm", "denied"), listOf(denied["kind"], denied["action"], denied["result"]))
        assertEquals(listOf("booking", bookingId.toString()), listOf(denied["target_type"], denied["target_id"]))
        assertEquals(hanbit.id, denied["tenant_id"])
        assertEquals("teacher", denied["actor_display"])
        edit("manager", """{"memo":"확정 부탁","status":"confirmed"}""", "req-ok").andExpect(status().isOk)
        assertEquals(mapOf("status" to listOf("requested", "confirmed")), items().last()["changes"].let { (it as Map<*, *>).filterKeys { k -> k == "status" } })
    }

    @Test
    fun `담당이 아닌 강사는 객체 규칙에 막혀 보안 기록이 남는다`() {
        edit("other", """{"memo":"내가 고칠래"}""", "req-rule").andExpect(status().isForbidden).andExpect(jsonPath("$.error").value("insufficient_scope"))
        val rows = security("req-rule")
        assertEquals(1, rows.size)
        assertEquals("booking.update", rows.single()["action"])
        assertEquals("rule", AuditJsonMeta.reason(rows.single()["meta"]))
        assertEquals("other", rows.single()["actor_display"])
        edit("manager", """{"memo":"원장은 모두 고친다"}""", "req-any").andExpect(status().isOk)
    }

    @Test
    fun `같은 테넌트로 말하지 않는 요청은 거부되고 테넌트 없이 기록된다`() {
        mvc.perform(get("/api/bookings").header("X-Demo-User", "teacher").header("X-Tenant", "hanbit").header("X-Request-ID", "req-mix").with { it.also { r -> r.serverName = "byeol.academy.test" } })
            .andExpect(status().isBadRequest).andExpect(jsonPath("$.error").value("tenant_mismatch"))
        val event = security("req-mix").single()
        assertEquals(listOf("tenant.resolve", "anonymous"), listOf(event["action"], event["actor_kind"]))
        assertEquals("tenant_mismatch", AuditJsonMeta.reason(event["meta"]))
        assertNull(event["tenant_id"])
    }

    @Test
    fun `타임라인은 테넌트 안에서만 보이고 로그인·스코프가 필요하다`() {
        timeline("outsider", tenant = "byeol").andExpect(status().isOk).andExpect(jsonPath("$.items").isEmpty)
        timeline("manager", type = "nothing").andExpect(status().isNotFound)
        timeline(null).andExpect(status().isUnauthorized)
        timeline("reader").andExpect(status().isForbidden).andExpect(jsonPath("$.error").value("insufficient_scope"))
        assertEquals(1, jdbc.queryForObject("select count(*) from kit_audit_event where kind = 'security' and action = 'audit.read'", Long::class.java))
    }

    @Test
    fun `역할 관리는 role 스코프가 있어야 하고 감사 사슬은 끊기지 않는다`() {
        mvc.perform(get("/kit/perm/roles").header("X-Demo-User", "teacher").header("X-Tenant", "hanbit")).andExpect(status().isForbidden)
        mvc.perform(get("/kit/perm/roles").header("X-Demo-User", "manager").header("X-Tenant", "hanbit")).andExpect(status().isOk)
            .andExpect(jsonPath("$.items[0].key").value("admin"))
        mvc.perform(get("/kit/perm/me").header("X-Demo-User", "teacher").header("X-Tenant", "hanbit")).andExpect(status().isOk)
            .andExpect(jsonPath("$.scopes[0]").value("audit.read"))
        edit("teacher", """{"memo":"사슬 시험"}""", "req-chain").andExpect(status().isOk)
        assertEquals(emptyList<String>(), verifier.verify().mapNotNull { it.broken?.toString() })
    }

    @Test
    fun `세션 사용자가 아닌 요청은 401 이고 틀린 본문은 400 이다`() {
        mvc.perform(patch("/api/bookings/$bookingId").header("X-Tenant", "hanbit").contentType(MediaType.APPLICATION_JSON).content("{}")).andExpect(status().isUnauthorized)
        edit("teacher", """{"nope":1}""", "req-bad").andExpect(status().isBadRequest).andExpect(jsonPath("$.fields.nope[0]").value("not_allowed"))
        edit("teacher", """{"status":"weird"}""", "req-bad2").andExpect(status().isBadRequest).andExpect(jsonPath("$.fields.status[0]").value("invalid"))
    }
}

private object AuditJsonMeta {
    fun reason(meta: Any?): String? = (JsonMapper.builder().build().readValue(meta.toString(), Map::class.java)["reason"] as String?)
}
