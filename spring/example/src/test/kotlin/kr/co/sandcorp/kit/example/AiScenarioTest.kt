package kr.co.sandcorp.kit.example

import jakarta.persistence.EntityManager
import kr.co.sandcorp.kit.ai.AiChecks
import kr.co.sandcorp.kit.ai.McpProposals
import kr.co.sandcorp.kit.ai.Proposals
import kr.co.sandcorp.kit.core.clock.KitClock
import kr.co.sandcorp.kit.core.tenancy.TenantRef
import kr.co.sandcorp.kit.core.tenancy.TenantRuntime
import kr.co.sandcorp.kit.core.tenancy.TenantService
import kr.co.sandcorp.kit.example.inquiry.Inquiry
import kr.co.sandcorp.kit.example.inquiry.InquiryMcpTools
import kr.co.sandcorp.kit.notify.Message
import kr.co.sandcorp.kit.perm.Role
import kr.co.sandcorp.kit.perm.RoleAssignment
import kr.co.sandcorp.kit.spring.KitAiProperties
import kr.co.sandcorp.kit.example.booking.BookingNotifications
import org.junit.jupiter.api.AfterEach
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.BeforeEach
import org.junit.jupiter.api.Test
import org.springframework.beans.factory.annotation.Autowired
import org.springframework.boot.webmvc.test.autoconfigure.AutoConfigureMockMvc
import org.springframework.boot.test.context.SpringBootTest
import org.springframework.http.MediaType
import org.springframework.jdbc.core.JdbcTemplate
import org.springframework.test.web.servlet.MockMvc
import org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get
import org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post
import org.springframework.test.web.servlet.result.MockMvcResultMatchers.jsonPath
import org.springframework.test.web.servlet.result.MockMvcResultMatchers.status
import org.springframework.transaction.PlatformTransactionManager
import org.springframework.transaction.support.TransactionTemplate
import java.math.BigDecimal

/**
 * S07 시나리오(`spec/modules/ai.md` 「데모」) — 상담 직원 A 가 문의 답장 초안을 만들면 승인 대기 제안이 서고, A 는 자기 제안을 승인하지 못하며,
 * 다른 상담 직원 B 가 초안을 고쳐 승인하면 AI 주체가 메일을 쌓고 문의가 `answered` 가 된다. 대시보드 요약은 한도를 넘으면 429 로 답한다.
 */
@SpringBootTest(properties = ["sandcorp.kit.testing=true"])
@AutoConfigureMockMvc
class AiScenarioTest {
    @Autowired lateinit var mvc: MockMvc

    @Autowired lateinit var em: EntityManager

    @Autowired lateinit var transactions: PlatformTransactionManager

    @Autowired lateinit var tenants: TenantService

    @Autowired lateinit var jdbc: JdbcTemplate

    @Autowired lateinit var notifications: BookingNotifications

    @Autowired lateinit var proposals: Proposals

    @Autowired lateinit var aiProps: KitAiProperties

    private lateinit var hanbit: TenantRef
    private var inquiryId = 0L

    private fun tx(block: () -> Unit) = TransactionTemplate(transactions).executeWithoutResult { block() }

    private fun clean() {
        listOf(
            "kit_ai_aiauthored", "kit_ai_rulerun", "kit_ai_proposal", "kit_ai_rule", "kit_ai_airun", "kit_ai_aibudget", "kit_notify_message", "kit_notify_template", "kit_core_outbox",
            "inquiry_inquiry", "booking_booking", "booking_student", "booking_course", "kit_audit_event", "kit_audit_chain_head", "kit_perm_roleassignment", "kit_core_membership",
        ).forEach { jdbc.update("delete from $it") }
        jdbc.update("delete from kit_perm_role where tenant_id is not null")
        jdbc.update("delete from kit_core_tenant where slug = 'ai-hanbit'")
    }

    private fun assign(user: String, roleKey: String) {
        val member = tenants.addMembership(hanbit.id, user)
        tx {
            val role = em.createQuery("select r from Role r where r.key = :k and r.tenantId is null", Role::class.java).setParameter("k", roleKey).singleResult
            em.persist(RoleAssignment(null, member.id!!, role.id!!, null, KitClock.now()))
        }
    }

    @BeforeEach
    fun seed() {
        clean()
        aiProps.monthlyLimitKrw = BigDecimal(50000)
        hanbit = tenants.create("ai-hanbit", "한빛 수학학원").ref()
        assign("counselor-a", "counselor")
        assign("counselor-b", "counselor")
        assign("manager", "admin")
        TenantRuntime.with(hanbit) {
            tx {
                notifications.installInquiryTemplate()
                inquiryId = Inquiry(name = "가상 학부모", email = "parent@example.com", subject = "수업 시간 문의", message = "토요일 수업이 있나요?").also { em.persist(it) }.id!!
            }
        }
    }

    @AfterEach
    fun reset() {
        TenantRuntime.reset()
        clean()
    }

    private fun json(user: String, method: String, path: String, body: String = "{}") = mvc.perform(
        (if (method == "GET") get(path) else post(path)).header("X-Demo-User", user).header("X-Tenant", "ai-hanbit").contentType(MediaType.APPLICATION_JSON).also { if (method != "GET") it.content(body) },
    )

    private fun draft(): String {
        val body = json("counselor-a", "POST", "/api/inquiries/$inquiryId/draft").andExpect(status().isCreated).andExpect(jsonPath("$.status").value("pending")).andExpect(jsonPath("$.ai_draft").value(true)).andReturn().response.contentAsString
        return Regex("\"id\":\"([0-9A-Z]{26})\"").find(body)!!.groupValues[1]
    }

    private fun messages(): List<Message> = TenantRuntime.with(hanbit) { TransactionTemplate(transactions).execute { em.createQuery("select m from Message m", Message::class.java).resultList.onEach { it.template } }!! }

    @Test
    fun `AI 초안은 승인 대기가 되고 본인은 승인하지 못하며 다른 상담 직원이 고쳐 승인하면 메일이 나간다`() {
        val id = draft()
        json("counselor-a", "POST", "/kit/ai/proposals/$id/approve").andExpect(status().isForbidden).andExpect(jsonPath("$.error").value("self_approval"))
        assertEquals(0, messages().size)
        json("counselor-b", "POST", "/kit/ai/proposals/$id/approve", """{"draft_text":"토요일 오전 10시에 수업이 있습니다."}""")
            .andExpect(status().isOk).andExpect(jsonPath("$.status").value("executed")).andExpect(jsonPath("$.edited").value(true)).andExpect(jsonPath("$.decided_by_user").value("counselor-b"))
        val sent = messages().single()
        assertEquals("토요일 오전 10시에 수업이 있습니다.", sent.vars["body"])
        assertEquals("proposal:$id", sent.idempotencyKey)
        assertEquals("answered", TenantRuntime.with(hanbit) { TransactionTemplate(transactions).execute { em.find(Inquiry::class.java, inquiryId)!!.status } })
        json("counselor-b", "POST", "/kit/ai/proposals/$id/approve").andExpect(status().isConflict).andExpect(jsonPath("$.error").value("proposal_conflict"))
        assertEquals(1, messages().size)
    }

    @Test
    fun `토큰이나 권한 없는 직원은 결정하지 못하고 반려하면 메일이 없다`() {
        val id = draft()
        json("manager", "POST", "/kit/ai/proposals/$id/reject", """{"note":"보류"}""").andExpect(status().isOk).andExpect(jsonPath("$.status").value("rejected"))
        json("nobody", "POST", "/kit/ai/proposals/$id/approve").andExpect(status().is4xxClientError)
        assertEquals(0, messages().size)
    }

    @Test
    fun `MCP 사람 승인 도구는 실행하지 않고 제안만 만들며 점검이 도구의 동작을 안다`() {
        val tools = InquiryMcpTools().tools()
        assertEquals("reply_inquiry", tools.single().name)
        assertTrue(tools.single().humanApproval)
        TenantRuntime.with(hanbit) {
            val principal = kr.co.sandcorp.kit.core.tenancy.Principal("kit:session", "counselor-a", kr.co.sandcorp.kit.core.tenancy.PrincipalKind.USER, kr.co.sandcorp.kit.core.tenancy.Via.WEB, userId = "counselor-a", tenantId = hanbit.id, membershipId = tenants.membership(hanbit.id, "counselor-a")!!.id, scopes = setOf("inquiry.reply"))
            val id = McpProposals(proposals).propose(principal, "inquiry.reply", mapOf("inquiry" to inquiryId, "body" to "MCP 초안")) as String
            assertEquals("mcp", proposals.load(id).origin)
            assertEquals("pending", proposals.load(id).status)
            assertEquals(emptyList<String>(), AiChecks.approvalTools(tools, proposals.actions))
        }
        assertEquals(0, messages().size)
    }

    @Test
    fun `대시보드 요약은 fake 제공자로 부르고 한도를 넘으면 429 이다`() {
        json("manager", "POST", "/api/dashboard/summary").andExpect(status().isCreated).andExpect(jsonPath("$.text").isNotEmpty).andExpect(jsonPath("$.ai_run").isNotEmpty)
        json("manager", "GET", "/kit/ai/budget").andExpect(status().isOk).andExpect(jsonPath("$.limit_krw").value("50000"))
        json("counselor-a", "GET", "/kit/ai/runs").andExpect(status().isForbidden) // 실행 기록은 원장(ai.read)만
        json("manager", "GET", "/kit/ai/runs").andExpect(status().isOk).andExpect(jsonPath("$.data[0].purpose").value("summary.daily"))
        aiProps.monthlyLimitKrw = BigDecimal.ZERO
        json("manager", "POST", "/api/dashboard/summary").andExpect(status().isTooManyRequests).andExpect(jsonPath("$.error").value("ai_budget_exceeded"))
        json("manager", "GET", "/kit/ai/connections").andExpect(status().isOk).andExpect(jsonPath("$.data[?(@.kind=='ai')].name").value("fake")).andExpect(jsonPath("$.data[?(@.kind=='notify')].status").isNotEmpty)
    }
}
