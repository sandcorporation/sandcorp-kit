package kr.co.sandcorp.kit.example.booking

import jakarta.persistence.EntityManager
import jakarta.servlet.http.HttpServletRequest
import kr.co.sandcorp.kit.core.clock.KitClock
import kr.co.sandcorp.kit.core.events.DeadlineBasis
import kr.co.sandcorp.kit.core.events.EventDelivery
import kr.co.sandcorp.kit.core.events.EventEnvelope
import kr.co.sandcorp.kit.core.events.SubscriberRegistry
import kr.co.sandcorp.kit.core.listing.ListSpec
import kr.co.sandcorp.kit.core.tenancy.Principal
import kr.co.sandcorp.kit.perm.Perm
import kr.co.sandcorp.kit.perm.requirePrincipal
import kr.co.sandcorp.kit.sheets.CellError
import kr.co.sandcorp.kit.sheets.Column
import kr.co.sandcorp.kit.sheets.ColumnType
import kr.co.sandcorp.kit.sheets.FileAnswer
import kr.co.sandcorp.kit.sheets.SaveRow
import kr.co.sandcorp.kit.sheets.SheetExport
import kr.co.sandcorp.kit.sheets.SheetMode
import kr.co.sandcorp.kit.sheets.SheetRegistry
import kr.co.sandcorp.kit.sheets.SheetSpec
import kr.co.sandcorp.kit.spring.SheetsImportCommitted
import kr.co.sandcorp.kit.spring.kitPrincipal
import org.springframework.context.event.EventListener
import org.springframework.http.HttpHeaders
import org.springframework.http.MediaType
import org.springframework.http.ResponseEntity
import org.springframework.stereotype.Component
import org.springframework.transaction.PlatformTransactionManager
import org.springframework.transaction.support.TransactionTemplate
import org.springframework.web.bind.annotation.GetMapping
import org.springframework.web.bind.annotation.RequestParam
import org.springframework.web.bind.annotation.RestController

const val UPDATE_STUDENT = "student.update"

/** 데모 시트(`spec/modules/sheets.md` 「데모 — 수강생 일괄 등록」) — 예약 목록 내보내기, 수강생 내보내기·일괄 등록. 목록 정의를 그대로 쓴다. */
@Component
class BookingSheets(private val em: EntityManager, private val perm: Perm, registry: SheetRegistry) {
    val bookings: SheetSpec<Booking> = SheetSpec(
        "bookings",
        ListSpec(
            em, Booking::class.java,
            fields = listOf("status", "memo", "starts_at", "course", "course__name", "student", "student__name", "student__phone"),
            search = listOf("student__name", "student__phone", "course__name", "memo"),
            filters = mapOf("status" to listOf("exact", "in"), "starts_at" to listOf("gte", "lte"), "course" to listOf("exact")),
            sorts = listOf("starts_at", "status"),
            defaultSort = listOf("-starts_at"),
        ),
        title = "예약",
        columns = listOf(
            Column("번호", "id", ColumnType.INT),
            Column("상태", "status", ColumnType.CHOICE, choices = mapOf(BookingStatus.REQUESTED to "신청", BookingStatus.CONFIRMED to "확정", BookingStatus.CANCELLED to "취소"), example = "신청"),
            Column("수업 시작", "starts_at", ColumnType.DATETIME, example = "2026-03-05 18:00"),
            Column("수업", "course__name", required = true, example = "수학 1반"),
            Column("학생", "student__name", required = true, example = "가상 학생 1"),
            Column("연락처", "student__phone", ColumnType.PHONE, example = "010-0000-0001"),
            Column("메모", "memo"),
        ),
    )

    val students: SheetSpec<Student> = registry.register(
        SheetSpec(
            "students",
            ListSpec(
                em, Student::class.java, fields = listOf("name", "phone", "email", "course", "course__name"),
                search = listOf("name", "phone"), filters = mapOf("course" to listOf("exact")), sorts = listOf("name", "phone"), defaultSort = listOf("name"),
            ),
            title = "수강생",
            columns = listOf(
                Column("이름", "name", required = true, example = "가상 학생 1"),
                Column("연락처", "phone", ColumnType.PHONE, required = true, example = "010-0000-0001"),
                Column("이메일", "email", ColumnType.EMAIL, example = "student1@example.com"),
                Column("수업", "course__name", parse = ::courseByName, example = "수학 1반"),
            ),
            keyFields = listOf("phone"), mode = SheetMode.UPSERT, writeScope = UPDATE_STUDENT,
            saveRow = SaveRow { principal, values, existing -> importStudent(principal, values, existing) },
        ),
    )

    /** 「수업」 열의 참조 — 지금 학원의 수업 이름. 없으면 `not_found`. */
    private fun courseByName(name: Any?): Any? =
        em.createQuery("select c from Course c where c.name = :name", Course::class.java).setParameter("name", name).resultList.firstOrNull() ?: throw CellError("not_found", "수업이 없다")

    /** 엑셀 일괄 등록의 줄 저장(upsert, key 연락처) — 파일에 있는 열만, 바뀐 필드만 저장한다. */
    private fun importStudent(principal: Principal, values: Map<String, Any?>, existing: Student?) {
        perm.require(principal, UPDATE_STUDENT)
        val student = existing ?: Student()
        if ("name" in values) values["name"].let { if (student.name != it) student.name = it as String }
        if ("phone" in values) values["phone"].let { if (student.phone != it) student.phone = it as String }
        if ("email" in values) ((values["email"] as String?) ?: "").let { if (student.email != it) student.email = it }
        if ("course__name" in values) (values["course__name"] as Course?).let { if (student.course?.id != it?.id) student.course = it }
        if (existing == null) em.persist(student)
    }
}

/** 가져오기 확정 사건을 구독 그룹마다 한 번 배달한다 — 확정과 같은 트랜잭션 안에서(`sheets.import.committed`). */
@Component
class ImportCommittedRelay(private val registry: SubscriberRegistry, private val delivery: EventDelivery) {
    @EventListener
    fun committed(event: SheetsImportCommitted) {
        val now = KitClock.now()
        val envelope = EventEnvelope(event.jobId, "kit", "sheets.import.committed", null, "ImportJob:${event.jobId}", now, now, DeadlineBasis.OCCURRED_AT, payload = mapOf("job" to event.jobId))
        registry.forEvent(envelope.name).forEach { delivery.deliver(envelope, it.group, it::invoke) }
    }
}

/** `GET /api/bookings/export`·`template.xlsx`, `GET /api/students/export`·`template.xlsx` — 목록 쿼리 그대로. */
@RestController
class SheetFilesController(private val sheets: BookingSheets, private val perm: Perm, private val transactions: PlatformTransactionManager) {
    private fun file(answer: FileAnswer): ResponseEntity<ByteArray> = ResponseEntity.ok()
        .contentType(MediaType.parseMediaType(answer.contentType))
        .header(HttpHeaders.CONTENT_DISPOSITION, "attachment; filename=\"${answer.fileName}\"")
        .body(answer.bytes)

    private fun principal(request: HttpServletRequest, scope: String): Principal = requirePrincipal(request.kitPrincipal()).also { perm.require(it, scope) }

    @GetMapping("/api/bookings/export")
    fun bookingExport(request: HttpServletRequest, @RequestParam params: Map<String, String>): ResponseEntity<ByteArray> {
        val principal = principal(request, READ_BOOKING)
        return file(TransactionTemplate(transactions).execute { SheetExport.export(sheets.bookings, principal.scopes, params) })
    }

    @GetMapping("/api/bookings/template.xlsx")
    fun bookingTemplate(request: HttpServletRequest): ResponseEntity<ByteArray> {
        principal(request, READ_BOOKING)
        return file(SheetExport.template(sheets.bookings))
    }

    @GetMapping("/api/students/export")
    fun studentExport(request: HttpServletRequest, @RequestParam params: Map<String, String>): ResponseEntity<ByteArray> {
        val principal = principal(request, UPDATE_STUDENT)
        return file(TransactionTemplate(transactions).execute { SheetExport.export(sheets.students, principal.scopes, params) })
    }

    @GetMapping("/api/students/template.xlsx")
    fun studentTemplate(request: HttpServletRequest): ResponseEntity<ByteArray> {
        principal(request, UPDATE_STUDENT)
        return file(SheetExport.template(sheets.students))
    }
}
