package kr.co.sandcorp.kit.example.inquiry

import jakarta.persistence.Column
import jakarta.persistence.Entity
import jakarta.persistence.EntityManager
import jakarta.persistence.GeneratedValue
import jakarta.persistence.GenerationType
import jakarta.persistence.Id
import jakarta.persistence.Table
import jakarta.servlet.http.HttpServletRequest
import kr.co.sandcorp.kit.ai.Action
import kr.co.sandcorp.kit.ai.ActionRegistry
import kr.co.sandcorp.kit.ai.AiService
import kr.co.sandcorp.kit.ai.AiJson
import kr.co.sandcorp.kit.ai.DefaultPrompt
import kr.co.sandcorp.kit.ai.Prompts
import kr.co.sandcorp.kit.ai.Proposals
import kr.co.sandcorp.kit.core.errors.InvalidArgs
import kr.co.sandcorp.kit.core.errors.NotFound
import kr.co.sandcorp.kit.core.tenancy.TenantScoped
import kr.co.sandcorp.kit.mcp.ArgSpec
import kr.co.sandcorp.kit.mcp.ArgType
import kr.co.sandcorp.kit.mcp.McpTools
import kr.co.sandcorp.kit.mcp.Tool
import kr.co.sandcorp.kit.notify.NotifyService
import kr.co.sandcorp.kit.notify.Related
import kr.co.sandcorp.kit.notify.Template
import kr.co.sandcorp.kit.notify.ChannelKind
import kr.co.sandcorp.kit.perm.Perm
import kr.co.sandcorp.kit.perm.requirePrincipal
import kr.co.sandcorp.kit.spring.kitPrincipal
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty
import org.springframework.stereotype.Component
import org.springframework.transaction.PlatformTransactionManager
import org.springframework.transaction.support.TransactionTemplate
import org.springframework.web.bind.annotation.PathVariable
import org.springframework.web.bind.annotation.PostMapping
import org.springframework.web.bind.annotation.RequestBody
import org.springframework.web.bind.annotation.RequestMapping
import org.springframework.web.bind.annotation.RestController

const val READ_INQUIRY = "inquiry.read"
const val REPLY_INQUIRY = "inquiry.reply"
const val INQUIRY_REPLY_ACTION = "inquiry.reply"
const val INQUIRY_REPLY_TEMPLATE = "inquiry.reply"

/** 학부모가 남긴 문의 — 답장은 AI 초안 → 승인 큐 → 메일. */
@Entity
@Table(name = "inquiry_inquiry")
class Inquiry(
    @Id @GeneratedValue(strategy = GenerationType.IDENTITY) var id: Long? = null,
    @Column(length = 200, nullable = false) var name: String = "",
    @Column(length = 254, nullable = false) var email: String = "",
    @Column(length = 200, nullable = false) var subject: String = "",
    @Column(nullable = false, columnDefinition = "text") var message: String = "",
    @Column(nullable = false, columnDefinition = "text") var body: String = "",
    @Column(length = 16, nullable = false) var status: String = "open",
    @Column(nullable = false) var version: Int = 1,
) : TenantScoped()

/**
 * 문의 답장 동작(`inquiry.reply`) — 승인되면 AI 주체가 메일(템플릿 `inquiry.reply`, 멱등 키 `proposal:<id>`)을 쌓고 문의를 `answered` 로 바꾼다.
 * 같은 제안(execution_key)으로 다시 불려도 메일은 한 통이다.
 */
@Component
@ConditionalOnProperty(prefix = "sandcorp.kit.ai", name = ["enabled"], havingValue = "true")
class InquiryAi(private val em: EntityManager, private val notify: NotifyService, actions: ActionRegistry, prompts: Prompts) {
    init {
        prompts.default(DefaultPrompt("reply.inquiry", "문의 제목: {{ subject }}\n문의 내용: {{ message }}", system = "학원 상담 직원의 답장 초안을 한국어로 쓴다."))
        prompts.default(DefaultPrompt("summary.daily", "예약 {{ bookings }}건 · 수강생 {{ students }}명", system = "오늘의 학원 현황을 한 줄로 요약한다."))
        actions.register(
            Action(
                INQUIRY_REPLY_ACTION, REPLY_INQUIRY,
                execute = { ctx, payload ->
                    val inquiry = checkNotNull(em.find(Inquiry::class.java, (payload["inquiry"] as Number).toLong()))
                    notify.send(INQUIRY_REPLY_TEMPLATE, inquiry.email, mapOf("body" to payload["body"].toString()), related = Related("inquiry.inquiry", inquiry.id.toString()), idempotencyKey = "proposal:${ctx.executionKey}")
                    inquiry.body = payload["body"].toString()
                    inquiry.status = "answered"
                    inquiry.version += 1
                    em.flush()
                    mapOf("inquiry" to inquiry.id, "status" to inquiry.status)
                },
                target = { payload -> em.find(Inquiry::class.java, (payload["inquiry"] as Number).toLong()) },
                preview = { payload -> mapOf("to" to em.find(Inquiry::class.java, (payload["inquiry"] as Number).toLong())?.email, "body" to payload["body"]) },
                draftField = "body",
                description = "문의 답장",
            ),
        )
    }
}

/** `POST /api/inquiries`(접수)·`POST /api/inquiries/{id}/draft`(AI 답장 초안 → 승인 대기 제안). */
@RestController
@RequestMapping("/api/inquiries")
@ConditionalOnProperty(prefix = "sandcorp.kit.ai", name = ["enabled"], havingValue = "true")
class InquiryController(
    private val em: EntityManager, private val transactions: PlatformTransactionManager, private val perm: Perm, private val ai: AiService, private val proposals: Proposals, private val json: AiJson,
) {
    @PostMapping
    fun create(@RequestBody body: Map<String, Any?>, request: HttpServletRequest): org.springframework.http.ResponseEntity<Map<String, Any?>> {
        val principal = requirePrincipal(request.kitPrincipal())
        perm.require(principal, READ_INQUIRY)
        fun text(key: String) = body[key] as? String ?: throw InvalidArgs("$key 가 필요하다", fields = mapOf(key to listOf("required")))
        val inquiry = TransactionTemplate(transactions).execute { Inquiry(name = text("name"), email = text("email"), subject = text("subject"), message = text("message")).also { em.persist(it); em.flush() } }
        return org.springframework.http.ResponseEntity.status(201).body(mapOf("id" to inquiry.id, "status" to inquiry.status))
    }

    @PostMapping("/{id}/draft")
    fun draft(@PathVariable id: Long, request: HttpServletRequest): org.springframework.http.ResponseEntity<Map<String, Any?>> {
        val principal = requirePrincipal(request.kitPrincipal())
        perm.require(principal, REPLY_INQUIRY)
        val inquiry = TransactionTemplate(transactions).execute { em.createQuery("select i from Inquiry i where i.id = :id", Inquiry::class.java).setParameter("id", id).resultList.firstOrNull() } ?: throw NotFound("문의가 없다")
        val record = ai.raiseFor(ai.run(principal, "reply.inquiry", mapOf("subject" to inquiry.subject, "message" to inquiry.message), "inquiry:${inquiry.id}"))
        val text = record.output?.get("text") as? String ?: ""
        val proposal = proposals.propose(principal, INQUIRY_REPLY_ACTION, mapOf("inquiry" to inquiry.id, "body" to text), draftText = text, reason = "AI 답장 초안", aiRun = record)
        return org.springframework.http.ResponseEntity.status(201).body(json.proposal(proposal))
    }
}

/** MCP 도구 `reply_inquiry`(사람 승인) — 실행하지 않고 제안만 만든다. */
@Component
@ConditionalOnProperty(prefix = "sandcorp.kit.mcp", name = ["resource"])
@ConditionalOnProperty(prefix = "sandcorp.kit.ai", name = ["enabled"], havingValue = "true")
class InquiryMcpTools : McpTools {
    override fun tools(): List<Tool> = listOf(
        Tool(
            "reply_inquiry", REPLY_INQUIRY,
            args = listOf(ArgSpec("inquiry", ArgType.Whole(), required = true), ArgSpec("body", ArgType.Text(1, 5000), required = true)),
            description = "문의에 답장을 제안한다(사람 승인 뒤 발송)", humanApproval = true, action = INQUIRY_REPLY_ACTION,
        ) { _, _ -> error("사람 승인 도구는 handler 를 부르지 않는다") },
    )
}

/** `POST /api/dashboard/summary`(스코프 `booking.read`) — `summary.daily` 를 부른다. 한도를 넘으면 429 `ai_budget_exceeded`. */
@RestController
@RequestMapping("/api/dashboard")
@ConditionalOnProperty(prefix = "sandcorp.kit.ai", name = ["enabled"], havingValue = "true")
class DashboardSummaryController(private val em: EntityManager, private val transactions: PlatformTransactionManager, private val perm: Perm, private val ai: AiService) {
    @PostMapping("/summary")
    fun summary(request: HttpServletRequest): org.springframework.http.ResponseEntity<Map<String, Any?>> {
        val principal = requirePrincipal(request.kitPrincipal())
        perm.require(principal, "booking.read")
        val (bookings, students) = TransactionTemplate(transactions).execute {
            em.createQuery("select count(b) from Booking b", Long::class.javaObjectType).singleResult to em.createQuery("select count(s) from Student s", Long::class.javaObjectType).singleResult
        }
        val record = ai.raiseFor(ai.run(principal, "summary.daily", mapOf("bookings" to bookings, "students" to students), "dashboard"))
        return org.springframework.http.ResponseEntity.status(201).body(mapOf("text" to (record.output?.get("text") ?: ""), "ai_run" to record.id, "created_at" to record.createdAt.toString()))
    }
}
