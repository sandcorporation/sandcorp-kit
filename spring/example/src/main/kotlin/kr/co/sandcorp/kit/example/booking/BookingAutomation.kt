package kr.co.sandcorp.kit.example.booking

import jakarta.persistence.Column
import jakarta.persistence.Entity
import jakarta.persistence.EntityManager
import jakarta.persistence.GeneratedValue
import jakarta.persistence.GenerationType
import jakarta.persistence.Id
import jakarta.persistence.PostPersist
import jakarta.persistence.Table
import kr.co.sandcorp.kit.ai.Action
import kr.co.sandcorp.kit.ai.ActionContext
import kr.co.sandcorp.kit.ai.ActionRegistry
import kr.co.sandcorp.kit.ai.Authored
import kr.co.sandcorp.kit.ai.DefaultPrompt
import kr.co.sandcorp.kit.ai.Prompts
import kr.co.sandcorp.kit.ai.Rule
import kr.co.sandcorp.kit.ai.RuleMode
import kr.co.sandcorp.kit.ai.Rules
import kr.co.sandcorp.kit.core.clock.KitClock
import kr.co.sandcorp.kit.core.errors.InvalidArgs
import kr.co.sandcorp.kit.core.errors.NotFound
import kr.co.sandcorp.kit.core.tenancy.Principal
import kr.co.sandcorp.kit.core.tenancy.Scoped
import kr.co.sandcorp.kit.core.tenancy.TenantScoped
import kr.co.sandcorp.kit.notify.NotifyService
import kr.co.sandcorp.kit.notify.Related
import kr.co.sandcorp.kit.perm.Perm
import org.springframework.beans.factory.ObjectProvider
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty
import org.springframework.stereotype.Component
import org.springframework.transaction.PlatformTransactionManager
import org.springframework.transaction.support.TransactionSynchronization
import org.springframework.transaction.support.TransactionSynchronizationManager
import org.springframework.transaction.support.TransactionTemplate
import java.time.Duration
import java.time.Instant
import java.time.LocalDate
import java.time.ZoneId

/** 예약을 분류하는 동작·규칙 스코프. */
const val CLASSIFY_BOOKING = "booking.classify"

/** 미납·결석 안내 초안을 만드는 동작·화면의 「다음 행동」 스코프. */
const val REMIND_BOOKING = "booking.remind"

/** 일일 요약을 대시보드에 싣는 동작·규칙 스코프. */
const val SUMMARIZE_BOOKING = "booking.summarize"

const val REMIND_UNPAID_ACTION = "booking.remind_unpaid"
const val CONTACT_ABSENT_ACTION = "booking.contact_absent"
const val DAILY_SUMMARY_ACTION = "booking.daily_summary"

/** 규칙의 트리거(사건) 이름. 주기 트리거(`unpaid`·`daily`)는 jobs Spring판이 없어 [BookingAutomation] 의 `fire…` 를 부르는 쪽이 주기를 정한다. */
object BookingEvents {
    const val CREATED = "booking.created"
    const val UNPAID = "booking.unpaid"
    const val ABSENT = "booking.absent"
    const val DAILY = "booking.daily"
}

/** 예약 분류 꼬리표 — 모르는 값은 `other`. */
object BookingTags {
    val ALL = listOf("trial", "regular", "makeup", "other")
}

/** 알림 템플릿 키 — 규칙 초안을 사람이 승인한 뒤 나가는 메일. */
const val UNPAID_REMINDER = "booking.unpaid"
const val ABSENT_CONTACT = "booking.absent"

/** 신청 뒤 이만큼 지나도 확정(결제)이 없으면 독촉 초안. */
val UNPAID_AFTER: Duration = Duration.ofDays(1)

private val SEOUL: ZoneId = ZoneId.of("Asia/Seoul")

/** 일일 요약(규칙 「일일 요약」, auto) — 날짜마다 한 줄, 글은 AI 가 쓴다(「AI 초안」 배지). */
@Entity
@Table(name = "booking_daily_summary")
class DailySummary(
    @Id @GeneratedValue(strategy = GenerationType.IDENTITY) var id: Long? = null,
    @Column(name = "summary_date", nullable = false) var date: LocalDate = LocalDate.EPOCH,
    @Column(name = "summary_text", nullable = false, columnDefinition = "text") var text: String = "",
    @Column(name = "created_at", nullable = false) var createdAt: Instant = KitClock.now(),
) : TenantScoped()

/**
 * 예약 저장(어느 입구든 — 화면·API·엑셀 가져오기) 직후 규칙 「신규 예약 분류」를 건다. 커밋 직전, 같은 트랜잭션에서
 * [BookingAutomation.created] 가 걸림을 쌓는다 — 롤백되면 걸림도 없다.
 */
@Component
class BookingCreatedListener(private val automation: ObjectProvider<BookingAutomation>) {
    @PostPersist
    fun persisted(booking: Booking) {
        val id = booking.id ?: return
        val target = automation.ifAvailable ?: return
        if (!TransactionSynchronizationManager.isSynchronizationActive()) return
        TransactionSynchronizationManager.registerSynchronization(object : TransactionSynchronization {
            override fun beforeCommit(readOnly: Boolean) {
                if (!readOnly) target.created(id)
            }
        })
    }
}

/**
 * 데모 자동화 규칙 넷(spec/modules/ai.md 「데모」):
 *
 * | 규칙 | 트리거 | 동작 | mode |
 * |---|---|---|---|
 * | 신규 예약 분류 | `booking.created`(저장 직후 — 모든 입구) | `booking.classify` | auto |
 * | 미납 독촉 초안 | `booking.unpaid`([fireUnpaid]) | `booking.remind_unpaid` | approve |
 * | 결석 연락 초안 | `booking.absent`([markAbsent]) | `booking.contact_absent` | approve |
 * | 일일 요약 | `booking.daily`([fireDaily]) | `booking.daily_summary` | auto |
 */
@Component
@ConditionalOnProperty(prefix = "sandcorp.kit.ai", name = ["enabled"], havingValue = "true")
class BookingAutomation(
    private val em: EntityManager,
    private val transactions: PlatformTransactionManager,
    private val perm: Perm,
    private val rules: Rules,
    private val authored: Authored,
    private val notify: NotifyService,
    private val scoped: Scoped,
    actions: ActionRegistry,
    prompts: Prompts,
) {
    private val tx = TransactionTemplate(transactions)

    init {
        prompts.default(
            DefaultPrompt(
                "summary.daily", "{{ date }} 수업 예약 현황\n- 전체 {{ total }}건: 요청 {{ requested }}, 확정 {{ confirmed }}, 취소 {{ cancelled }}\n- 수강생 {{ students }}명",
                system = "너는 학원 운영 도우미다. 숫자만 근거로 세 줄 이내로 요약한다.", params = mapOf("max_tokens" to 300, "temperature" to 0.2),
            ),
        )
        prompts.default(
            DefaultPrompt(
                "classify.booking", "수업: {{ course }}\n수강생: {{ student }}\n메모: {{ memo }}",
                system = "너는 학원 예약 분류기다. 예약을 trial(체험)·regular(정규)·makeup(보강)·other 중 하나로 고른다.",
                params = mapOf("max_tokens" to 50, "temperature" to 0),
                outputSchema = mapOf("type" to "object", "properties" to mapOf("label" to mapOf("enum" to BookingTags.ALL)), "required" to listOf("label")),
            ),
        )
        prompts.default(
            DefaultPrompt(
                "remind.unpaid", "수강생: {{ student }}\n수업: {{ course }}",
                system = "너는 학원 행정 직원이다. 수강 신청 뒤 결제가 안 된 수강생에게 정중한 안내 메일 초안을 세 줄 이내로 쓴다. 금액·기한은 지어내지 않는다.",
                params = mapOf("max_tokens" to 300, "temperature" to 0.3),
            ),
        )
        prompts.default(
            DefaultPrompt(
                "contact.absent", "수강생: {{ student }}\n수업: {{ course }}",
                system = "너는 학원 담임이다. 수업에 결석한 수강생에게 안부와 보강 안내를 세 줄 이내로 쓴다. 보강 일정은 지어내지 말고 확인 뒤 알려 준다고 쓴다.",
                params = mapOf("max_tokens" to 300, "temperature" to 0.3),
            ),
        )
        prompts.default(
            DefaultPrompt(
                "search.booking", "{{ text }}",
                system = "너는 학원 예약 검색 도우미다. 사람이 쓴 검색 문장을 목록 인자로 바꾼다. status 는 requested·confirmed·cancelled 중 하나, 날짜는 YYYY-MM-DD. 모르면 비운다.",
                params = mapOf("max_tokens" to 100, "temperature" to 0),
                outputSchema = mapOf(
                    "type" to "object",
                    "properties" to mapOf(
                        "status" to mapOf("enum" to listOf("requested", "confirmed", "cancelled")),
                        "course__name" to mapOf("type" to "string"),
                        "starts_at__gte" to mapOf("type" to "string"),
                        "starts_at__lte" to mapOf("type" to "string"),
                    ),
                ),
            ),
        )
        actions.register(Action(CLASSIFY_BOOKING, CLASSIFY_BOOKING, execute = ::classify, target = { payload -> findBooking(payload) }, description = "예약에 분류 붙이기"))
        for ((key, template) in listOf(REMIND_UNPAID_ACTION to UNPAID_REMINDER, CONTACT_ABSENT_ACTION to ABSENT_CONTACT)) {
            actions.register(
                Action(
                    key, REMIND_BOOKING, execute = { ctx, payload -> mail(ctx, payload, template) }, target = { payload -> findBooking(payload) }, preview = ::preview, draftField = "body",
                    description = if (template == UNPAID_REMINDER) "수강생에게 미납 안내 발송" else "수강생에게 결석 연락 발송",
                ),
            )
        }
        actions.register(Action(DAILY_SUMMARY_ACTION, SUMMARIZE_BOOKING, execute = ::dailySummary, draftField = "text", description = "대시보드에 요약 싣기"))
    }

    // ── 사건 ──────────────────────────────────────────────────────────────

    private fun fieldsOf(booking: Booking): Map<String, Any?> = linkedMapOf(
        "booking" to booking.id, "status" to booking.status, "course" to booking.course?.name.orEmpty(), "student" to booking.student?.name.orEmpty(), "memo" to booking.memo,
    )

    /** 예약이 저장됐다 — [BookingCreatedListener] 가 커밋 직전에 부른다(같은 트랜잭션). */
    fun created(bookingId: Long) {
        val booking = em.find(Booking::class.java, bookingId) ?: return
        rules.fire(BookingEvents.CREATED, fieldsOf(booking), "booking:$bookingId")
    }

    /** 결석 표시(담당 강사·원장). 처음 표시할 때만 규칙이 걸린다. */
    fun markAbsent(principal: Principal, bookingId: Long): Booking {
        perm.require(principal, UPDATE_BOOKING)
        val found = tx.execute { scoped.getScoped(Booking::class.java, bookingId).also { it.course?.name; it.student?.name } }
        perm.require(principal, UPDATE_BOOKING, found, "booking", bookingId) // 거부 기록은 트랜잭션 밖에서
        return tx.execute {
            val first = em.createQuery("update Booking b set b.absentAt = :now where b.id = :id and b.absentAt is null").setParameter("now", KitClock.now()).setParameter("id", bookingId).executeUpdate()
            val booking = scoped.getScoped(Booking::class.java, bookingId).also { em.refresh(it) }
            if (first == 1) rules.fire(BookingEvents.ABSENT, fieldsOf(booking), "booking:$bookingId")
            booking
        }
    }

    /** [at] 에서 [UNPAID_AFTER] 전에 신청하고 아직 확정 안 된 예약마다 `booking.unpaid` — 예약마다 한 번. 쌓은 걸림 수. */
    fun fireUnpaid(at: Instant): Int = tx.execute {
        em.createQuery("select b from Booking b where b.status = :s and b.createdAt <= :at order by b.id", Booking::class.java)
            .setParameter("s", BookingStatus.REQUESTED).setParameter("at", at.minus(UNPAID_AFTER)).resultList
            .sumOf { rules.fire(BookingEvents.UNPAID, fieldsOf(it), "booking:${it.id}").size }
    }

    /** 그날 현황으로 `booking.daily` — [dedupe](회차 키)마다 한 번. */
    fun fireDaily(day: LocalDate, dedupe: String): Int = tx.execute { rules.fire(BookingEvents.DAILY, todayCounts(day), dedupe).size }

    /** 그날(서울, 기본 오늘) 수업 예약 현황 — 요약 프롬프트 변수, 규칙 「일일 요약」 사건 필드. */
    fun todayCounts(day: LocalDate = KitClock.now().atZone(SEOUL).toLocalDate()): Map<String, Any?> {
        val start = day.atStartOfDay(SEOUL).toInstant()
        val by = em.createQuery("select b.status, count(b) from Booking b where b.startsAt >= :a and b.startsAt < :b group by b.status", Array<Any?>::class.java)
            .setParameter("a", start).setParameter("b", start.plus(Duration.ofDays(1))).resultList.associate { it[0] as String to (it[1] as Number).toLong() }
        return linkedMapOf(
            "date" to day.toString(), "total" to by.values.sum(), "requested" to (by[BookingStatus.REQUESTED] ?: 0L), "confirmed" to (by[BookingStatus.CONFIRMED] ?: 0L),
            "cancelled" to (by[BookingStatus.CANCELLED] ?: 0L), "students" to em.createQuery("select count(s) from Student s", Long::class.javaObjectType).singleResult,
        )
    }

    // ── 동작 ──────────────────────────────────────────────────────────────

    private fun bookingId(payload: Map<String, Any?>): Long {
        val value = payload["booking"]
        if (value !is Number || value is Double || value is Float) throw InvalidArgs("예약 번호가 필요하다", fields = mapOf("booking" to listOf("required")))
        return value.toLong()
    }

    private fun findBooking(payload: Map<String, Any?>): Booking? = runCatching { scoped.getScoped(Booking::class.java, bookingId(payload)) }.getOrNull()

    private fun booking(payload: Map<String, Any?>): Booking = runCatching { scoped.getScoped(Booking::class.java, bookingId(payload)) }.getOrElse { if (it is InvalidArgs) throw it else throw NotFound("예약이 없다") }

    private fun classify(ctx: ActionContext, payload: Map<String, Any?>): Any? {
        val label = payload["label"]
        val tag = if (label is String && label in BookingTags.ALL) label else "other"
        val booking = booking(payload)
        perm.require(ctx.principal, CLASSIFY_BOOKING, booking)
        if (booking.tag != tag) booking.tag = tag
        em.flush()
        authored.mark(booking, "tag", ctx.proposal.aiRun, ctx.proposal, ctx.proposal.edited)
        return mapOf("booking" to booking.id, "tag" to tag)
    }

    private fun preview(payload: Map<String, Any?>): Any? {
        val booking = booking(payload)
        return mapOf("to" to booking.student?.name, "course" to booking.course?.name, "body" to payload["body"])
    }

    private fun mail(ctx: ActionContext, payload: Map<String, Any?>, template: String): Any? {
        val body = payload["body"]
        if (body !is String || body.isBlank()) throw InvalidArgs("본문이 비었다", fields = mapOf("body" to listOf("required")))
        val booking = booking(payload)
        perm.require(ctx.principal, REMIND_BOOKING, booking)
        val student = booking.student ?: throw NotFound("수강생이 없다")
        if (student.email.isEmpty()) throw InvalidArgs("수강생 메일 주소가 없다", fields = mapOf("email" to listOf("required")))
        notify.send(
            template, student.email, mapOf("student" to student.name, "course" to booking.course?.name.orEmpty(), "body" to body),
            related = Related("booking.booking", booking.id.toString()), idempotencyKey = "proposal:${ctx.executionKey}",
        )
        return mapOf("booking" to booking.id, "sent" to template)
    }

    private fun dailySummary(ctx: ActionContext, payload: Map<String, Any?>): Any? {
        val day = payload["date"]
        val text = payload["text"]
        if (day !is String || text !is String || text.isBlank()) throw InvalidArgs("날짜·요약이 필요하다", fields = mapOf("text" to listOf("required")))
        val date = LocalDate.parse(day)
        val summary = em.createQuery("select s from DailySummary s where s.date = :d", DailySummary::class.java).setParameter("d", date).resultList.firstOrNull()
            ?: DailySummary(date = date, text = text).also { em.persist(it) }
        summary.text = text
        em.flush()
        authored.mark(summary, "text", ctx.proposal.aiRun, ctx.proposal, ctx.proposal.edited)
        return mapOf("date" to day)
    }

    // ── 설치 ──────────────────────────────────────────────────────────────

    private fun ensure(owner: Principal, name: String, trigger: String, purpose: String, action: String, mode: String, scope: String, condition: List<Map<String, Any?>> = emptyList()): Rule =
        tx.execute { em.createQuery("select r from Rule r where r.name = :n", Rule::class.java).setParameter("n", name).resultList.firstOrNull() }
            ?: rules.saveRule(owner, name, trigger, purpose, action, listOf(scope), condition, mode)

    /** 데모 규칙 넷을 지금 학원에 깐다(owner = 원장 웹 세션). 같은 이름이 있으면 그대로. */
    fun installRules(owner: Principal): List<Rule> {
        val requested = listOf(mapOf("field" to "status", "op" to "eq", "value" to BookingStatus.REQUESTED))
        return listOf(
            ensure(owner, "신규 예약 분류", BookingEvents.CREATED, "classify.booking", CLASSIFY_BOOKING, RuleMode.AUTO, CLASSIFY_BOOKING, requested),
            ensure(owner, "미납 독촉 초안", BookingEvents.UNPAID, "remind.unpaid", REMIND_UNPAID_ACTION, RuleMode.APPROVE, REMIND_BOOKING),
            ensure(owner, "결석 연락 초안", BookingEvents.ABSENT, "contact.absent", CONTACT_ABSENT_ACTION, RuleMode.APPROVE, REMIND_BOOKING),
            ensure(owner, "일일 요약", BookingEvents.DAILY, "summary.daily", DAILY_SUMMARY_ACTION, RuleMode.AUTO, SUMMARIZE_BOOKING),
        )
    }
}
