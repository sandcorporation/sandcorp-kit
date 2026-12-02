package kr.co.sandcorp.kit.example

import jakarta.persistence.EntityManager
import kr.co.sandcorp.kit.ai.AiAuthored
import kr.co.sandcorp.kit.ai.AiSlots
import kr.co.sandcorp.kit.ai.FakeProvider
import kr.co.sandcorp.kit.ai.FakeStep
import kr.co.sandcorp.kit.ai.LlmResponse
import kr.co.sandcorp.kit.ai.Proposal
import kr.co.sandcorp.kit.ai.ProposalStatus
import kr.co.sandcorp.kit.ai.Rule
import kr.co.sandcorp.kit.ai.RuleRun
import kr.co.sandcorp.kit.ai.Rules
import kr.co.sandcorp.kit.ai.RunStatus
import kr.co.sandcorp.kit.ai.Usage
import kr.co.sandcorp.kit.core.clock.KitClock
import kr.co.sandcorp.kit.core.ext.AccountRef
import kr.co.sandcorp.kit.core.errors.NotPermitted
import kr.co.sandcorp.kit.core.ext.KitSlotResolver
import kr.co.sandcorp.kit.core.tenancy.Principal
import kr.co.sandcorp.kit.core.tenancy.PrincipalKind
import kr.co.sandcorp.kit.core.tenancy.TenantRef
import kr.co.sandcorp.kit.core.tenancy.TenantRuntime
import kr.co.sandcorp.kit.core.tenancy.TenantService
import kr.co.sandcorp.kit.core.tenancy.Via
import kr.co.sandcorp.kit.example.booking.Booking
import kr.co.sandcorp.kit.example.booking.BookingAutomation
import kr.co.sandcorp.kit.example.booking.BookingNotifications
import kr.co.sandcorp.kit.example.booking.BookingStatus
import kr.co.sandcorp.kit.example.booking.Course
import kr.co.sandcorp.kit.example.booking.DailySummary
import kr.co.sandcorp.kit.example.booking.Student
import kr.co.sandcorp.kit.notify.Message
import kr.co.sandcorp.kit.perm.EffectiveScopes
import kr.co.sandcorp.kit.perm.Role
import kr.co.sandcorp.kit.perm.RoleAssignment
import org.junit.jupiter.api.AfterEach
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertFalse
import org.junit.jupiter.api.Assertions.assertThrows
import org.junit.jupiter.api.Assertions.assertTrue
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
import org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post
import org.springframework.test.web.servlet.result.MockMvcResultMatchers.jsonPath
import org.springframework.test.web.servlet.result.MockMvcResultMatchers.status
import org.springframework.transaction.PlatformTransactionManager
import org.springframework.transaction.support.TransactionTemplate
import java.time.Duration
import java.time.Instant
import java.time.ZoneId
import tools.jackson.databind.JsonNode
import tools.jackson.databind.json.JsonMapper

/**
 * S08 시나리오 — 같은 UI 의 화면 넷(대시보드·예약 목록·예약 상세·자동화)이 부르는 JSON 과 데모 자동화 규칙 넷
 * (`spec/modules/ai.md` 「데모」, Django 판 `test_ui_dashboard_automation.py`·`test_automation_rules.py` 와 같은 장면).
 */
@SpringBootTest(properties = ["sandcorp.kit.testing=true"])
@AutoConfigureMockMvc
class ScreensScenarioTest {
    @Autowired lateinit var mvc: MockMvc

    @Autowired lateinit var em: EntityManager

    @Autowired lateinit var transactions: PlatformTransactionManager

    @Autowired lateinit var tenants: TenantService

    @Autowired lateinit var jdbc: JdbcTemplate

    @Autowired lateinit var resolver: KitSlotResolver

    @Autowired lateinit var rules: Rules

    @Autowired lateinit var effective: EffectiveScopes

    @Autowired lateinit var automation: BookingAutomation

    @Autowired lateinit var notifications: BookingNotifications

    private val mapper = JsonMapper.builder().build()
    private val seoul = ZoneId.of("Asia/Seoul")
    private lateinit var hanbit: TenantRef
    private var courseId = 0L
    private var studentId = 0L

    private fun <T> tx(block: () -> T): T = TransactionTemplate(transactions).execute { block() }!!

    private fun clean() {
        listOf(
            "kit_ai_aiauthored", "kit_ai_rulerun", "kit_ai_proposal", "kit_ai_rule", "kit_ai_airun", "kit_ai_aibudget", "kit_notify_message", "kit_notify_template", "kit_core_outbox",
            "booking_daily_summary", "booking_booking", "booking_student", "booking_course", "kit_audit_event", "kit_audit_chain_head", "kit_perm_roleassignment", "kit_core_membership",
        ).forEach { jdbc.update("delete from $it") }
        jdbc.update("delete from kit_perm_role where tenant_id is not null")
        jdbc.update("delete from kit_core_tenant where slug = 'scr-hanbit'")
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
        hanbit = tenants.create("scr-hanbit", "한빛 수학학원").ref()
        listOf("manager" to "admin", "manager2" to "admin", "viewer" to "viewer").forEach { (user, role) -> assign(user, role) }
        TenantRuntime.with(hanbit) {
            tx {
                notifications.installTemplates()
                val course = Course(name = "수학 1반").also { em.persist(it) }
                val student = Student(name = "가상 학생 김", phone = "010-0000-0001", email = "kim@example.com", course = course).also { em.persist(it) }
                em.flush()
                courseId = course.id!!
                studentId = student.id!!
            }
        }
    }

    @AfterEach
    fun reset() {
        TenantRuntime.reset()
        clean()
    }

    // ── 도우미 ────────────────────────────────────────────────────────────

    private fun http(user: String?, method: String, path: String, body: String? = null): ResultActions {
        val request = if (method == "GET") get(path) else if (method == "PATCH") patch(path) else post(path)
        if (user != null) request.header("X-Demo-User", user)
        request.header("X-Tenant", "scr-hanbit").contentType(MediaType.APPLICATION_JSON)
        if (body != null) request.content(body)
        return mvc.perform(request)
    }

    private fun JsonNode.items(): List<JsonNode> = values().toList()

    private fun json(result: ResultActions) = mapper.readTree(result.andReturn().response.contentAsString)

    private fun principal(user: String): Principal = TenantRuntime.with(hanbit) {
        val member = tenants.membership(hanbit.id, user)!!
        Principal("kit:session", user, PrincipalKind.USER, Via.WEB, userId = user, tenantId = hanbit.id, membershipId = member.id, scopes = effective.ofMembership(member.id!!), display = user)
    }

    private fun book(status: String = BookingStatus.REQUESTED, memo: String = "", startsAt: Instant? = KitClock.now(), createdAt: Instant = KitClock.now(), studentIdOf: Long = studentId): Long = TenantRuntime.with(hanbit) {
        tx {
            val booking = Booking(course = em.find(Course::class.java, courseId), student = em.find(Student::class.java, studentIdOf), status = status, memo = memo, startsAt = startsAt, createdAt = createdAt)
            em.persist(booking)
            em.flush()
            booking.id!!
        }
    }

    private fun answer(text: String = "초안", json: Any? = null) = FakeStep.Answer(LlmResponse(text, Usage(10, 5), "small", json = json))

    private fun <T> withFake(vararg steps: FakeStep, block: () -> T): T {
        val fake = FakeProvider(emptyMap(), AccountRef(AiSlots.NAME, "fake", "default", "default")).script(*steps)
        return AiSlots.PROVIDER.override(mapOf("fake" to fake), resolver).use { block() }
    }

    private fun processDue() = TenantRuntime.with(hanbit) { rules.processDue() }

    private fun runs(): List<RuleRun> = TenantRuntime.with(hanbit) { tx { em.createQuery("select r from RuleRun r order by r.createdAt, r.id", RuleRun::class.java).resultList.onEach { it.rule?.name } } }

    private fun proposals(): List<Proposal> = TenantRuntime.with(hanbit) { tx { em.createQuery("select p from Proposal p order by p.id", Proposal::class.java).resultList } }

    private fun messages(): List<Message> = TenantRuntime.with(hanbit) { tx { em.createQuery("select m from Message m", Message::class.java).resultList.onEach { it.template } } }

    private fun tagOf(id: Long): String = TenantRuntime.with(hanbit) { tx { em.find(Booking::class.java, id).tag } }

    private fun install() = TenantRuntime.with(hanbit) { automation.installRules(principal("manager")) }

    // ── 자동화 규칙 넷 ────────────────────────────────────────────────────

    @Test
    fun `규칙 넷을 깔면 이름마다 하나이고 다시 깔아도 그대로다`() {
        val first = install()
        assertEquals(listOf("신규 예약 분류", "미납 독촉 초안", "결석 연락 초안", "일일 요약"), first.map { it.name })
        assertEquals(listOf("auto", "approve", "approve", "auto"), first.map { it.mode })
        assertEquals(first.map { it.id }, install().map { it.id })
        assertEquals(4, TenantRuntime.with(hanbit) { tx { em.createQuery("select count(r) from Rule r", Long::class.javaObjectType).singleResult } })
    }

    @Test
    fun `신규 예약은 어느 입구로 만들어도 사람 없이 분류되고 AI 초안 배지가 붙는다`() {
        install()
        withFake(answer(json = mapOf("label" to "trial")), answer(json = mapOf("label" to "invented"))) {
            val id = book(memo = "체험 수업 신청")
            assertEquals(listOf(RunStatus.PENDING), runs().map { it.status }) // 저장 직후 걸림이 쌓인다
            assertEquals(1, processDue()["processed"])
            assertEquals("trial", tagOf(id))
            val badge = TenantRuntime.with(hanbit) { tx { em.createQuery("select a from AiAuthored a where a.field = 'tag'", AiAuthored::class.java).singleResult } }
            assertEquals(id.toString(), badge.targetId)
            assertFalse(badge.edited)
            assertEquals(listOf(ProposalStatus.EXECUTED), proposals().map { it.status })
            val other = book(memo = "모르는 분류")
            processDue()
            assertEquals("other", tagOf(other)) // 모르는 값은 other
        }
        val confirmed = book(status = BookingStatus.CONFIRMED)
        assertEquals(2, runs().size) // 조건(status = requested)이 안 맞으면 걸리지 않는다
        assertEquals("", tagOf(confirmed))
    }

    @Test
    fun `미납 독촉 초안은 규칙 주인이 승인하지 못하고 다른 원장이 승인하면 메일이 나가며 예약마다 한 번만 걸린다`() {
        install()
        val now = KitClock.now()
        val old = book(createdAt = now.minus(Duration.ofDays(2)), memo = "신청만")
        book(createdAt = now.minus(Duration.ofHours(2))) // 하루가 안 됐다
        book(status = BookingStatus.CONFIRMED, createdAt = now.minus(Duration.ofDays(3))) // 확정됐다
        assertEquals(1, TenantRuntime.with(hanbit) { automation.fireUnpaid(now) })
        assertEquals(0, TenantRuntime.with(hanbit) { automation.fireUnpaid(now) }) // 예약마다 한 번
        val unpaid = runs().single { it.rule?.name == "미납 독촉 초안" }
        assertEquals(old, (unpaid.fields["booking"] as Number).toLong())
        withFake(answer("미납 안내 초안입니다.")) { TenantRuntime.with(hanbit) { rules.process(unpaid.id) } }
        val draft = proposals().single { it.actionKey == "booking.remind_unpaid" }
        assertEquals(ProposalStatus.PENDING, draft.status)
        assertEquals("미납 안내 초안입니다.", draft.draftText)
        http("manager", "POST", "/kit/ai/proposals/${draft.id}/approve").andExpect(status().isForbidden).andExpect(jsonPath("$.error").value("self_approval"))
        assertEquals(0, messages().count { it.template?.key == "booking.unpaid" })
        http("manager2", "POST", "/kit/ai/proposals/${draft.id}/approve", """{"draft_text":"결제 안내드립니다. 확인 부탁드립니다."}""")
            .andExpect(status().isOk).andExpect(jsonPath("$.status").value("executed"))
        val mail = messages().single { it.template?.key == "booking.unpaid" }
        assertEquals("kim@example.com", mail.recipient)
        assertEquals("proposal:${draft.id}", mail.idempotencyKey)
        assertEquals("결제 안내드립니다. 확인 부탁드립니다.", mail.vars["body"])
    }

    @Test
    fun `결석 표시는 처음만 규칙을 걸고 승인하면 연락 메일이 나간다`() {
        install()
        val id = book(status = BookingStatus.CONFIRMED)
        val manager = principal("manager")
        val first = TenantRuntime.with(hanbit) { automation.markAbsent(manager, id) }
        assertTrue(first.absentAt != null)
        TenantRuntime.with(hanbit) { automation.markAbsent(manager, id) }
        val absent = runs().filter { it.rule?.name == "결석 연락 초안" }
        assertEquals(1, absent.size) // 두 번째 표시는 걸리지 않는다
        withFake(answer("결석하셨네요. 보강 일정은 확인 뒤 알려 드립니다.")) { processDue() }
        val draft = proposals().single { it.actionKey == "booking.contact_absent" }
        http("manager2", "POST", "/kit/ai/proposals/${draft.id}/approve").andExpect(status().isOk).andExpect(jsonPath("$.status").value("executed"))
        assertEquals(1, messages().count { it.template?.key == "booking.absent" })
        assertThrows(NotPermitted::class.java) { TenantRuntime.with(hanbit) { automation.markAbsent(principal("viewer"), id) } } // 열람자는 표시하지 못한다
    }

    @Test
    fun `일일 요약 규칙은 그날 요약을 싣고 같은 회차에는 한 번만 걸린다`() {
        install()
        val today = KitClock.now().atZone(seoul).toLocalDate()
        book(status = BookingStatus.CONFIRMED)
        withFake(answer("오늘 예약 1건."), answer("오늘 예약 1건 — 두 번째.")) {
            assertEquals(1, TenantRuntime.with(hanbit) { automation.fireDaily(today, "daily:1") })
            assertEquals(0, TenantRuntime.with(hanbit) { automation.fireDaily(today, "daily:1") })
            processDue()
            assertEquals(1, TenantRuntime.with(hanbit) { automation.fireDaily(today, "daily:2") })
            processDue()
        }
        val summary = TenantRuntime.with(hanbit) { tx { em.createQuery("select s from DailySummary s", DailySummary::class.java).resultList.single() } }
        assertEquals(today, summary.date) // 같은 날은 덮는다 — 한 줄
        assertEquals("오늘 예약 1건 — 두 번째.", summary.text)
        val badges = TenantRuntime.with(hanbit) { tx { em.createQuery("select a from AiAuthored a where a.targetType = 'DailySummary'", AiAuthored::class.java).resultList } }
        assertEquals(1, badges.size)
    }

    // ── 화면 넷이 부르는 JSON ─────────────────────────────────────────────

    @Test
    fun `대시보드는 숫자 넷과 추이와 할 일을 주고 할 일은 스코프를 따른다`() {
        install()
        val now = KitClock.now()
        val today = now.atZone(seoul).toLocalDate()
        book(startsAt = now) // 확정 대기
        book(status = BookingStatus.CONFIRMED, startsAt = now)
        book(status = BookingStatus.CANCELLED, startsAt = now)
        val tree = json(http("manager", "GET", "/api/dashboard").andExpect(status().isOk))
        assertEquals(today.toString(), tree["date"].asString())
        assertEquals(listOf("month", "requested", "cancelled", "students"), tree["stats"].items().map { it["key"].asString() })
        assertEquals(listOf(2L, 1L, 1L, 1L), tree["stats"].items().map { it["value"].asLong() }) // 이번 달 살아 있는 예약 2(취소 제외)·확정 대기 1·취소 1·수강생 1
        assertEquals(today.dayOfMonth, tree["trend"].size())
        assertEquals(2, tree["trend"].items().last()["value"].asInt())
        assertEquals(listOf("bookings.requested"), tree["tasks"].items().map { it["key"].asString() })
        assertTrue(tree["summary"].isNull)
        // AI 초안 승인 대기는 승인 스코프가 있는 사람에게만 싣는다.
        TenantRuntime.with(hanbit) { automation.fireUnpaid(now.plus(Duration.ofDays(2))) }
        withFake(answer("미납 안내")) { processDue() }
        val withPending = json(http("manager", "GET", "/api/dashboard"))["tasks"].items().map { it["key"].asString() }
        assertTrue("ai.pending" in withPending)
        val viewer = json(http("viewer", "GET", "/api/dashboard").andExpect(status().isOk))
        assertEquals(listOf("bookings.requested"), viewer["tasks"].items().map { it["key"].asString() })
        http(null, "GET", "/api/dashboard").andExpect(status().isUnauthorized)
        http("nobody", "GET", "/api/dashboard").andExpect(status().is4xxClientError)
    }

    @Test
    fun `요약 만들기는 201 로 오늘 요약을 남기고 대시보드가 그것을 싣는다`() {
        val made = json(http("manager", "POST", "/api/dashboard/summary").andExpect(status().isCreated))
        assertTrue(made["text"].asString().isNotEmpty())
        val tree = json(http("viewer", "GET", "/api/dashboard"))
        assertEquals(made["text"].asString(), tree["summary"]["text"].asString())
        assertEquals(made["ai_run"].asString(), tree["summary"]["ai_run"].asString())
    }

    @Test
    fun `예약 목록은 기간 필터와 쪽 번호를 받고 한 건 보기는 같은 필드를 준다`() {
        val inside = book(startsAt = Instant.parse("2026-11-10T01:00:00Z"), memo = "안")
        book(startsAt = Instant.parse("2026-12-20T01:00:00Z"), memo = "밖")
        val list = json(
            http("manager", "GET", "/api/bookings?filter[starts_at__gte]=2026-11-01&filter[starts_at__lte]=2026-11-30&page=1&page_size=20&sort=starts_at").andExpect(status().isOk),
        )
        assertEquals(listOf(inside), list["items"].items().map { it["id"].asLong() })
        assertEquals(1L, list["total"].asLong())
        assertEquals(20, list["page_size"].asInt())
        assertEquals(listOf("id", "status", "memo", "starts_at", "course", "course__name", "student", "student__name", "student__phone").sorted(), list["items"][0].propertyNames().sorted())
        val detail = json(http("manager", "GET", "/api/bookings/$inside").andExpect(status().isOk))
        assertEquals("수학 1반", detail["course__name"].asString())
        assertEquals("가상 학생 김", detail["student__name"].asString())
        http("manager", "GET", "/api/bookings/999999").andExpect(status().isNotFound)
        http("manager", "GET", "/api/bookings?filter[memo]=안").andExpect(status().isBadRequest) // 허용 필터 밖
        http(null, "GET", "/api/bookings").andExpect(status().isUnauthorized)
    }

    @Test
    fun `자연어 검색은 허용 칸만 목록 조건으로 돌려주고 없으면 q 로 돌려준다`() {
        withFake(
            answer(json = mapOf("status" to "confirmed", "course__name" to "수학 1반", "starts_at__gte" to "2026-11-01", "evil" to "x")),
            answer(json = emptyMap<String, Any?>()),
            answer(json = mapOf("status" to "confirmed")),
        ) {
            val one = json(http("viewer", "POST", "/api/bookings/search", """{"text":"11월 확정된 수학 1반"}""").andExpect(status().isOk))
            assertEquals(mapOf("status" to "confirmed", "course__name" to "수학 1반", "starts_at__gte" to "2026-11-01"), one["query"]["filter"].properties().associate { it.key to it.value.asString() })
            assertTrue(one["query"]["q"] == null)
            val two = json(http("viewer", "POST", "/api/bookings/search", """{"text":"김"}"""))
            assertEquals("김", two["query"]["q"].asString())
            assertTrue(two["query"]["filter"] == null)
            json(http("manager", "POST", "/api/bookings/search", """{"text":"확정"}""")).also { assertTrue(it["ai_run"].asString().isNotEmpty()) }
        }
        http("viewer", "POST", "/api/bookings/search", """{"text":""}""").andExpect(status().isBadRequest)
        http(null, "POST", "/api/bookings/search", """{"text":"김"}""").andExpect(status().isUnauthorized)
    }

    @Test
    fun `다음 행동은 remind 스코프 보유자에게만 보이고 만들면 승인 대기 초안이 서며 열린 제안이 있으면 후보가 사라진다`() {
        val id = book()
        val confirmed = book(status = BookingStatus.CONFIRMED)
        assertEquals(0, json(http("viewer", "GET", "/api/bookings/$id/next").andExpect(status().isOk))["data"].size()) // remind 스코프 없음
        assertEquals(0, json(http("manager", "GET", "/api/bookings/$confirmed/next"))["data"].size()) // 미확정이 아니다
        val candidates = json(http("manager", "GET", "/api/bookings/$id/next"))["data"]
        assertEquals(listOf("remind_unpaid"), candidates.items().map { it["key"].asString() })
        http("viewer", "POST", "/api/bookings/$id/next/remind_unpaid").andExpect(status().isForbidden)
        http("manager", "POST", "/api/bookings/$id/next/nothing").andExpect(status().isNotFound)
        val made = json(http("manager", "POST", "/api/bookings/$id/next/remind_unpaid").andExpect(status().isCreated))
        assertEquals("pending", made["status"].asString())
        assertEquals("booking.remind_unpaid", made["action"].asString())
        assertEquals(0, json(http("manager", "GET", "/api/bookings/$id/next"))["data"].size()) // 열린 제안이 있다
        http("manager", "POST", "/api/bookings/$id/next/remind_unpaid").andExpect(status().isNotFound)
        http("manager", "GET", "/api/bookings/999999/next").andExpect(status().isNotFound)
    }

    @Test
    fun `자동화 화면 입구는 ai 스코프를 따르고 규칙을 끌 수 있다`() {
        install()
        val list = json(http("manager", "GET", "/kit/ai/rules").andExpect(status().isOk))["data"]
        assertEquals(4, list.size())
        assertEquals(setOf("신규 예약 분류", "미납 독촉 초안", "결석 연락 초안", "일일 요약"), list.items().map { it["name"].asString() }.toSet())
        http("manager", "GET", "/kit/ai/connections").andExpect(status().isOk)
        http("manager", "GET", "/kit/ai/proposals").andExpect(status().isOk)
        http("viewer", "GET", "/kit/ai/rules").andExpect(status().isForbidden)
        http("viewer", "GET", "/kit/ai/proposals").andExpect(status().isForbidden)
        val rule = list.items().first { it["name"].asString() == "신규 예약 분류" }
        http("viewer", "PATCH", "/kit/ai/rules/${rule["id"].asLong()}", """{"enabled":false}""").andExpect(status().isForbidden)
        http("manager", "PATCH", "/kit/ai/rules/${rule["id"].asLong()}", """{"enabled":false}""").andExpect(status().isOk).andExpect(jsonPath("$.enabled").value(false))
        book() // 꺼진 규칙은 걸리지 않는다
        assertEquals(0, runs().size)
        assertTrue(TenantRuntime.with(hanbit) { tx { !em.find(Rule::class.java, rule["id"].asLong()).enabled } })
    }

    @Test
    fun `꺼진 규칙의 걸림은 트랜잭션 밖에서도 skipped 로 마감된다`() {
        val rule = install().first()
        book()
        http("manager", "PATCH", "/kit/ai/rules/${rule.id}", """{"enabled":false}""").andExpect(status().isOk)
        assertEquals(1, processDue()["processed"])
        val run = runs().single()
        assertEquals(RunStatus.SKIPPED, run.status)
        assertEquals("rule_disabled", run.failure)
    }
}
