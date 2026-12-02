package kr.co.sandcorp.kit.example.booking

import jakarta.persistence.EntityManager
import jakarta.servlet.http.HttpServletRequest
import kr.co.sandcorp.kit.ai.AiJson
import kr.co.sandcorp.kit.ai.AiService
import kr.co.sandcorp.kit.ai.AiRun
import kr.co.sandcorp.kit.ai.AiStatus
import kr.co.sandcorp.kit.ai.Proposals
import kr.co.sandcorp.kit.ai.ProposalStatus
import kr.co.sandcorp.kit.ai.RunStatus
import kr.co.sandcorp.kit.core.clock.KitClock
import kr.co.sandcorp.kit.core.errors.InvalidArgs
import kr.co.sandcorp.kit.core.errors.NotFound
import kr.co.sandcorp.kit.core.listing.ListResult
import kr.co.sandcorp.kit.core.listing.ListSpec
import kr.co.sandcorp.kit.core.tenancy.Principal
import kr.co.sandcorp.kit.core.tenancy.Scoped
import kr.co.sandcorp.kit.perm.Decision
import kr.co.sandcorp.kit.perm.Perm
import kr.co.sandcorp.kit.perm.requirePrincipal
import kr.co.sandcorp.kit.spring.kitPrincipal
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty
import org.springframework.http.ResponseEntity
import org.springframework.stereotype.Component
import org.springframework.transaction.PlatformTransactionManager
import org.springframework.transaction.support.TransactionTemplate
import org.springframework.web.bind.annotation.GetMapping
import org.springframework.web.bind.annotation.PathVariable
import org.springframework.web.bind.annotation.PostMapping
import org.springframework.web.bind.annotation.RequestBody
import org.springframework.web.bind.annotation.RequestMapping
import org.springframework.web.bind.annotation.RequestParam
import org.springframework.web.bind.annotation.RestController
import java.time.Duration
import java.time.ZoneId

private val SEOUL: ZoneId = ZoneId.of("Asia/Seoul")

/** 자연어 검색 결과로 받는 목록 인자 — 목록 정의([BookingList])가 다시 거른다. */
private val SEARCH_KEYS = listOf("status", "course__name", "starts_at__gte", "starts_at__lte")

const val SUMMARY_PURPOSE = "summary.daily"
const val SEARCH_PURPOSE = "search.booking"
const val REMIND_PURPOSE = "remind.unpaid"

/** 예약 목록 정의 — HTTP 목록·한 건 보기·자연어 검색의 읽기 규칙이 같은 정의를 쓴다. */
@Component
class BookingList(em: EntityManager) {
    val spec: ListSpec<Booking> = ListSpec(
        em, Booking::class.java,
        fields = listOf("status", "memo", "starts_at", "course", "course__name", "student", "student__name", "student__phone"),
        search = listOf("student__name", "student__phone", "course__name", "memo"),
        filters = mapOf(
            "status" to listOf("exact", "in"), "course" to listOf("exact", "in"), "student" to listOf("exact"), "student__name" to listOf("exact"),
            "student__phone" to listOf("exact"), "starts_at" to listOf("gte", "lte"),
        ),
        sorts = listOf("status", "starts_at", "course__name", "student__name", "student__phone"),
    )
}

/** `GET /api/bookings`(목록 쿼리)·`GET /api/bookings/{id}` — 스코프 `booking.read`. */
@RestController
@RequestMapping("/api/bookings")
class BookingUiController(private val list: BookingList, private val perm: Perm, private val transactions: PlatformTransactionManager) {
    @GetMapping
    fun list(request: HttpServletRequest, @RequestParam params: Map<String, String>): Map<String, Any?> {
        val principal = requirePrincipal(request.kitPrincipal())
        perm.require(principal, READ_BOOKING)
        return when (val result = TransactionTemplate(transactions).execute { list.spec.run(principal.scopes, params) }) {
            is ListResult.Items -> linkedMapOf("items" to result.page.items, "total" to result.page.total, "page" to result.page.page, "page_size" to result.page.pageSize)
            is ListResult.Groups -> linkedMapOf("groups" to result.page.groups.map { linkedMapOf("key" to it.key, "count" to it.count) }, "total" to result.page.total)
        }
    }

    @GetMapping("/{id}")
    fun detail(@PathVariable id: Long, request: HttpServletRequest): Map<String, Any?> {
        val principal = requirePrincipal(request.kitPrincipal())
        perm.require(principal, READ_BOOKING)
        return TransactionTemplate(transactions).execute { list.spec.row(principal.scopes, id) } ?: throw NotFound("예약이 없다")
    }
}

/**
 * 관리자 UI(`@sandcorp-kit/ui`, 같은 화면)가 쓰는 데모 JSON(spec/modules/ai.md 「데모」 — 대시보드·자연어 검색·다음 행동).
 * 화면은 여기서 준 필드만 그린다. 스코프가 없는 사람에게는 그 칸을 싣지 않는다(클라이언트에서 가리지 않는다).
 */
@RestController
@ConditionalOnProperty(prefix = "sandcorp.kit.ai", name = ["enabled"], havingValue = "true")
class BookingScreensController(
    private val em: EntityManager,
    private val transactions: PlatformTransactionManager,
    private val perm: Perm,
    private val ai: AiService,
    private val proposals: Proposals,
    private val json: AiJson,
    private val scoped: Scoped,
    private val automation: BookingAutomation,
    private val list: BookingList,
) {
    private val tx = TransactionTemplate(transactions)

    private fun principal(request: HttpServletRequest, scope: String): Principal = requirePrincipal(request.kitPrincipal()).also { perm.require(it, scope) }

    private fun count(jpql: String, vararg params: Pair<String, Any?>): Long = em.createQuery(jpql, Long::class.javaObjectType).also { q -> params.forEach { q.setParameter(it.first, it.second) } }.singleResult

    private fun summary(day: String): Map<String, Any?>? {
        val latest = em.createQuery("select r from AiRun r where r.purpose = :p and r.inputRef = :i and r.status = :s order by r.createdAt desc, r.id desc", AiRun::class.java)
            .setParameter("p", SUMMARY_PURPOSE).setParameter("i", "dashboard:$day").setParameter("s", AiStatus.OK).setMaxResults(1).resultList.firstOrNull() ?: return null
        return linkedMapOf("text" to (latest.output?.get("text") ?: "").toString(), "ai_run" to latest.id, "created_at" to latest.createdAt.toString())
    }

    /** 할 일 — 볼 수 있는 것만 싣는다. */
    private fun tasks(principal: Principal): List<Map<String, Any?>> {
        val out = mutableListOf<Map<String, Any?>>()
        val requested = count("select count(b) from Booking b where b.status = :s", "s" to BookingStatus.REQUESTED)
        if (requested > 0) out += linkedMapOf("key" to "bookings.requested", "label" to "확정 대기 예약 ${requested}건", "tone" to "warn", "href" to "/bookings?status=requested")
        if (perm.check(principal, "ai.approve") is Decision.Allowed) {
            val pending = count("select count(p) from Proposal p where p.status = :s", "s" to ProposalStatus.PENDING)
            if (pending > 0) out += linkedMapOf("key" to "ai.pending", "label" to "AI 초안 승인 대기 ${pending}건", "tone" to "warn", "href" to "/automation")
        }
        if (perm.check(principal, "ai.read") is Decision.Allowed) {
            val failed = count("select count(r) from RuleRun r where r.status = :s and r.createdAt >= :since", "s" to RunStatus.FAILED, "since" to KitClock.now().minus(Duration.ofDays(7)))
            if (failed > 0) out += linkedMapOf("key" to "ai.failed", "label" to "자동화 실패 ${failed}건", "tone" to "bad", "href" to "/automation")
        }
        return out
    }

    /** `GET /api/dashboard` — 이번 달(서울) 숫자 넷·날짜별 예약 추이·할 일·오늘 AI 요약. */
    @GetMapping("/api/dashboard")
    fun dashboard(request: HttpServletRequest): Map<String, Any?> {
        val principal = principal(request, READ_BOOKING)
        return tx.execute {
            val today = KitClock.now().atZone(SEOUL).toLocalDate()
            val first = today.withDayOfMonth(1)
            val start = first.atStartOfDay(SEOUL).toInstant()
            val end = first.plusMonths(1).atStartOfDay(SEOUL).toInstant()
            val month = "b.startsAt >= :a and b.startsAt < :b"
            val params = arrayOf<Pair<String, Any?>>("a" to start, "b" to end)
            val live = count("select count(b) from Booking b where $month and b.status <> :c", *params, "c" to BookingStatus.CANCELLED)
            val perDay = em.createQuery("select b.startsAt from Booking b where $month and b.status <> :c", java.time.Instant::class.java)
                .setParameter("a", start).setParameter("b", end).setParameter("c", BookingStatus.CANCELLED).resultList
                .groupingBy { it.atZone(SEOUL).toLocalDate().toString() }.eachCount()
            val trend = generateSequence(first) { it.plusDays(1) }.takeWhile { !it.isAfter(today) }.map { linkedMapOf("date" to it.toString(), "value" to (perDay[it.toString()] ?: 0)) }.toList()
            val label = "${first.monthValue}월"
            linkedMapOf(
                "date" to today.toString(),
                "stats" to listOf(
                    linkedMapOf("key" to "month", "label" to "$label 예약", "value" to live, "unit" to "건"),
                    linkedMapOf("key" to "requested", "label" to "확정 대기", "value" to count("select count(b) from Booking b where b.status = :s", "s" to BookingStatus.REQUESTED), "unit" to "건"),
                    linkedMapOf("key" to "cancelled", "label" to "$label 취소", "value" to count("select count(b) from Booking b where $month and b.status = :c", *params, "c" to BookingStatus.CANCELLED), "unit" to "건"),
                    linkedMapOf("key" to "students", "label" to "수강생", "value" to count("select count(s) from Student s"), "unit" to "명"),
                ),
                "trend" to trend,
                "tasks" to tasks(principal),
                "summary" to summary(today.toString()),
            )
        }
    }

    /** `POST /api/dashboard/summary` — 오늘 요약을 만든다(fake). 한도 초과는 429 오류 형식. */
    @PostMapping("/api/dashboard/summary")
    fun summarize(request: HttpServletRequest): ResponseEntity<Map<String, Any?>> {
        val principal = principal(request, READ_BOOKING)
        val counts = tx.execute { automation.todayCounts() }
        val record = ai.raiseFor(ai.run(principal, SUMMARY_PURPOSE, counts, "dashboard:${counts["date"]}"))
        return ResponseEntity.status(201).body(linkedMapOf("text" to (record.output?.get("text") ?: "").toString(), "ai_run" to record.id, "created_at" to record.createdAt.toString()))
    }

    /** `POST /api/bookings/search {text}` — 자연어 → 목록 인자(`q`·`filter`). AI 가 준 값 중 허용 칸이고 읽을 수 있는 필터만 싣고, 하나도 없으면 `q = text`. */
    @PostMapping("/api/bookings/search")
    fun search(@RequestBody(required = false) body: Map<String, Any?>?, request: HttpServletRequest): Map<String, Any?> {
        val principal = principal(request, READ_BOOKING)
        val text = (body?.get("text") as? String)?.trim()
        if (text.isNullOrEmpty() || text.length > 200) throw InvalidArgs("검색어가 필요하다", fields = mapOf("text" to listOf("invalid")))
        val record = ai.raiseFor(ai.run(principal, SEARCH_PURPOSE, mapOf("text" to text), "search"))
        val found = record.output?.get("json") as? Map<*, *> ?: emptyMap<Any?, Any?>()
        val filters = linkedMapOf<String, String>()
        for (key in SEARCH_KEYS) {
            val value = found[key]
            val path = if (key.startsWith("starts_at")) key.substringBefore("__") else key
            if (value is String && value.isNotEmpty() && list.spec.readable(path, principal.scopes)) filters[key] = value
        }
        return linkedMapOf("query" to (if (filters.isNotEmpty()) mapOf("filter" to filters) else mapOf("q" to text)), "ai_run" to record.id)
    }

    private fun nextActions(principal: Principal, booking: Booking): List<Map<String, String>> {
        if (booking.status != BookingStatus.REQUESTED) return emptyList()
        if (perm.check(principal, REMIND_BOOKING, booking) !is Decision.Allowed) return emptyList()
        val open = count(
            "select count(p) from Proposal p where p.actionKey = :a and p.status = :s and p.targetType = :t and p.targetId = :i",
            "a" to REMIND_UNPAID_ACTION, "s" to ProposalStatus.PENDING, "t" to "Booking", "i" to booking.id.toString(),
        ) > 0
        if (open) return emptyList()
        return listOf(mapOf("key" to "remind_unpaid", "label" to "미납 안내 메일 초안", "reason" to "신청 뒤 확정(결제)이 없다"))
    }

    private fun find(principal: Principal, id: Long): Booking {
        perm.require(principal, READ_BOOKING)
        return runCatching { scoped.getScoped(Booking::class.java, id).also { it.course?.name; it.student?.name } }.getOrElse { throw if (it is NotFound) it else NotFound("예약이 없다") }
    }

    /** `GET /api/bookings/{id}/next` — AI 다음 행동 후보(만들 수 있는 사람에게만). */
    @GetMapping("/api/bookings/{id}/next")
    fun next(@PathVariable id: Long, request: HttpServletRequest): Map<String, Any?> {
        val principal = requirePrincipal(request.kitPrincipal())
        return mapOf("data" to tx.execute { nextActions(principal, find(principal, id)) })
    }

    /** `POST /api/bookings/{id}/next/{key}` — 초안을 만들어 승인 큐에 올린다(201 제안). 후보가 아니면 404. */
    @PostMapping("/api/bookings/{id}/next/{key}")
    fun propose(@PathVariable id: Long, @PathVariable key: String, request: HttpServletRequest): ResponseEntity<Map<String, Any?>> {
        val principal = requirePrincipal(request.kitPrincipal())
        val booking = tx.execute { find(principal, id) }
        perm.require(principal, REMIND_BOOKING, booking)
        if (tx.execute { nextActions(principal, booking) }.none { it["key"] == key }) throw NotFound("할 수 있는 다음 행동이 아니다")
        val record = ai.raiseFor(ai.run(principal, REMIND_PURPOSE, mapOf("student" to booking.student?.name, "course" to booking.course?.name), "booking:${booking.id}"))
        val text = (record.output?.get("text") ?: "").toString()
        val proposal = proposals.propose(principal, REMIND_UNPAID_ACTION, mapOf("booking" to booking.id, "body" to text), draftText = text, reason = "신청 뒤 확정(결제)이 없다", aiRun = record)
        return ResponseEntity.status(201).body(json.proposal(proposal))
    }
}
