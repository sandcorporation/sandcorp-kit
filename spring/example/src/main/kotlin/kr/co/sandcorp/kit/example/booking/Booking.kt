package kr.co.sandcorp.kit.example.booking

import jakarta.persistence.Column
import jakarta.persistence.Entity
import jakarta.persistence.EntityManager
import jakarta.persistence.GeneratedValue
import jakarta.persistence.GenerationType
import jakarta.persistence.Id
import jakarta.persistence.JoinColumn
import jakarta.persistence.ManyToOne
import jakarta.persistence.Table
import kr.co.sandcorp.kit.audit.AuditTracking
import kr.co.sandcorp.kit.core.clock.KitClock
import kr.co.sandcorp.kit.core.errors.InvalidArgs
import kr.co.sandcorp.kit.core.listing.ReadScope
import kr.co.sandcorp.kit.core.scopes.Scopes
import kr.co.sandcorp.kit.core.tenancy.Membership
import kr.co.sandcorp.kit.core.tenancy.Principal
import kr.co.sandcorp.kit.core.tenancy.Scoped
import kr.co.sandcorp.kit.core.tenancy.TenantScoped
import kr.co.sandcorp.kit.perm.Perm
import kr.co.sandcorp.kit.perm.PermRules
import kr.co.sandcorp.kit.spring.kitPrincipal
import jakarta.servlet.http.HttpServletRequest
import org.springframework.boot.CommandLineRunner
import org.springframework.data.jpa.domain.Specification
import org.springframework.http.ResponseEntity
import org.springframework.stereotype.Component
import org.springframework.stereotype.Service
import org.springframework.transaction.PlatformTransactionManager
import org.springframework.transaction.support.TransactionTemplate
import org.springframework.web.bind.annotation.GetMapping
import org.springframework.web.bind.annotation.PatchMapping
import org.springframework.web.bind.annotation.PathVariable
import org.springframework.web.bind.annotation.RequestBody
import org.springframework.web.bind.annotation.RequestMapping
import org.springframework.web.bind.annotation.RequestParam
import org.springframework.web.bind.annotation.RestController
import java.time.Instant

const val READ_BOOKING = "booking.read"
const val UPDATE_BOOKING = "booking.update"

/** 담당이 아닌 수업의 예약도 고치는 스코프(원장). 없으면 객체 규칙 [OwnCourseOnly] 가 막는다. */
const val UPDATE_ANY_BOOKING = "booking.update_any"
const val CONFIRM_BOOKING = "booking.confirm"

@Entity
@Table(name = "booking_student", uniqueConstraints = [jakarta.persistence.UniqueConstraint(name = "booking_student_phone", columnNames = ["tenant_id", "phone"])])
class Student(
    @Id @GeneratedValue(strategy = GenerationType.IDENTITY) var id: Long? = null,
    @Column(length = 200, nullable = false) var name: String = "",
    @ReadScope("student.read_contact") @Column(length = 32, nullable = false) var phone: String = "",
    @ReadScope("student.read_contact") @Column(length = 254, nullable = false) var email: String = "",
    @ManyToOne @JoinColumn(name = "course_id") var course: Course? = null,
) : TenantScoped()

@Entity
@Table(name = "booking_course")
class Course(
    @Id @GeneratedValue(strategy = GenerationType.IDENTITY) var id: Long? = null,
    @Column(length = 200, nullable = false) var name: String = "",
    @ManyToOne @JoinColumn(name = "instructor_id") var instructor: Membership? = null,
) : TenantScoped()

object BookingStatus {
    const val REQUESTED = "requested"
    const val CONFIRMED = "confirmed"
    const val CANCELLED = "cancelled"
    val ALL = setOf(REQUESTED, CONFIRMED, CANCELLED)
}

@Entity
@Table(name = "booking_booking")
class Booking(
    @Id @GeneratedValue(strategy = GenerationType.IDENTITY) var id: Long? = null,
    @ManyToOne(optional = false) @JoinColumn(name = "course_id") var course: Course? = null,
    @ManyToOne(optional = false) @JoinColumn(name = "student_id") var student: Student? = null,
    @Column(length = 16, nullable = false) var status: String = BookingStatus.REQUESTED,
    @Column(length = 200, nullable = false) var memo: String = "",
    @Column(name = "starts_at") var startsAt: Instant? = null,
    @Column(name = "created_at", nullable = false) var createdAt: Instant = KitClock.now(),
) : TenantScoped()

/** 데모 객체 규칙 — 담당 강사만 자기 수업의 예약을 고친다(spec/modules/perm.md 「데모」). 판단과 쿼리 조건이 같은 뜻의 짝이다. */
@Component
class OwnCourseOnly(rules: PermRules) {
    init {
        rules.register(
            "OwnCourseOnly", UPDATE_BOOKING, Booking::class.java,
            test = { principal, booking -> Scopes.has(principal.scopes, UPDATE_ANY_BOOKING) || (booking.course?.instructor?.id.let { it != null && it == principal.membershipId }) },
            filter = { principal ->
                when {
                    Scopes.has(principal.scopes, UPDATE_ANY_BOOKING) -> Specification { _, _, cb -> cb.conjunction() }
                    principal.membershipId == null -> Specification { _, _, cb -> cb.disjunction() }
                    else -> Specification { root, _, cb -> cb.equal(root.get<Course>("course").get<Membership>("instructor").get<Long>("id"), principal.membershipId) }
                }
            },
        )
    }
}

/** 예약 수정 — 한 트랜잭션, 거부는 롤백 뒤에도 보안 기록에 남는다. */
@Service
class BookingService(
    private val em: EntityManager,
    private val transactions: PlatformTransactionManager,
    private val perm: Perm,
    private val scoped: Scoped,
    private val notifications: BookingNotifications,
) {
    fun load(id: Long): Booking = TransactionTemplate(transactions).execute { scoped.getScoped(Booking::class.java, id).also { it.course?.name; it.student?.name } }

    internal fun updateChanges(principal: Principal, id: Long, changes: Map<String, Any?>): Booking {
        if (changes.isEmpty() || !UPDATABLE.containsAll(changes.keys)) throw InvalidArgs("고칠 수 없는 값이다", fields = changes.keys.associateWith { listOf("not_allowed") })
        perm.require(principal, UPDATE_BOOKING)
        perm.require(principal, UPDATE_BOOKING, load(id), "booking", id)
        return TransactionTemplate(transactions).execute {
            val booking = scoped.getScoped(Booking::class.java, id)
            if ("memo" in changes) booking.memo = changes["memo"] as String
            if ("starts_at" in changes) booking.startsAt = changes["starts_at"] as Instant?
            em.flush()
            if ("starts_at" in changes) notifications.syncReminder(booking)
            booking
        }
    }

    /**
     * 메모를 고치고 상태를 바꾼다. `booking.update` 와 객체 규칙(담당 강사, 원장은 `booking.update_any`)이 필요하고,
     * `confirmed` 로 바꾸려면 `booking.confirm` 도 필요하다. 상태 바꾸기가 거부되면 메모도 그대로다(롤백).
     */
    fun update(principal: Principal, id: Long, memo: String?, status: String?): Booking {
        perm.require(principal, UPDATE_BOOKING)
        // 객체 규칙(담당 강사만)은 트랜잭션 밖에서 — 거부 기록이 어느 DB 에서나 남는다.
        perm.require(principal, UPDATE_BOOKING, load(id), "booking", id)
        return TransactionTemplate(transactions).execute {
            val booking = scoped.getScoped(Booking::class.java, id)
            if (memo != null) booking.memo = memo
            if (status != null && status != booking.status) {
                if (status == BookingStatus.CONFIRMED) perm.require(principal, CONFIRM_BOOKING, booking, "booking", id)
                booking.status = status
                em.flush()
                if (status == BookingStatus.CONFIRMED) notifications.confirmed(booking) // 확정과 같은 트랜잭션 — 롤백되면 메일도 없다
                notifications.syncReminder(booking)
            }
            em.flush()
            booking
        }
    }
}

/** MCP `update_booking` 이 고치는 칸 — 메모·시간만. 상태는 [BookingService.update] 와 전용 동작으로만. */
private val UPDATABLE = setOf("memo", "starts_at")

/**
 * 메모·시간만 고친다(MCP `update_booking`). [changes] 의 키만 바꾼다(`starts_at` 이 `null` 이면 시간 지우기). 권한은 [BookingService.update] 와 같다.
 */
fun BookingService.updateFields(principal: Principal, id: Any, changes: Map<String, Any?>): Booking = updateChanges(principal, id as Long, changes)

/** `GET /api/bookings`·`PATCH /api/bookings/{id}` — 데모 예약 API(spec/openapi/audit.yaml). */
@RestController
@RequestMapping("/api/bookings")
class BookingController(private val service: BookingService, private val perm: Perm, private val em: EntityManager, private val transactions: PlatformTransactionManager) {
    private fun json(booking: Booking): Map<String, Any?> = linkedMapOf(
        "id" to booking.id, "course" to booking.course?.id, "course__name" to booking.course?.name, "student" to booking.student?.id,
        "student__name" to booking.student?.name, "status" to booking.status, "memo" to booking.memo, "starts_at" to booking.startsAt?.toString(),
    )

    @GetMapping
    fun list(request: HttpServletRequest, @RequestParam params: Map<String, String>): Map<String, Any?> {
        val principal = kr.co.sandcorp.kit.perm.requirePrincipal(request.kitPrincipal())
        perm.require(principal, READ_BOOKING)
        return TransactionTemplate(transactions).execute {
            val rows = em.createQuery("select b from Booking b order by b.id", Booking::class.java).resultList
            mapOf("items" to rows.map(::json), "total" to rows.size)
        }
    }

    @PatchMapping("/{id}")
    fun update(@PathVariable id: Long, @RequestBody body: Map<String, Any?>, request: HttpServletRequest): ResponseEntity<Map<String, Any?>> {
        val principal = kr.co.sandcorp.kit.perm.requirePrincipal(request.kitPrincipal())
        val unknown = body.keys - setOf("memo", "status")
        if (unknown.isNotEmpty()) throw InvalidArgs("모르는 키가 있다", fields = unknown.associateWith { listOf("not_allowed") })
        val memo = body["memo"]?.let { it as? String ?: throw InvalidArgs("메모가 틀렸다", fields = mapOf("memo" to listOf("invalid"))) }
        val status = body["status"]?.let { it as? String ?: throw InvalidArgs("상태가 틀렸다", fields = mapOf("status" to listOf("invalid"))) }
        if (memo != null && memo.length > 200) throw InvalidArgs("메모가 틀렸다", fields = mapOf("memo" to listOf("invalid")))
        if (status != null && status !in BookingStatus.ALL) throw InvalidArgs("상태가 틀렸다", fields = mapOf("status" to listOf("invalid")))
        val booking = service.update(principal, id, memo, status)
        return ResponseEntity.ok(TransactionTemplate(transactions).execute { json(service.load(booking.id!!)) })
    }
}

/** 추적 선언 — 예약의 열 일곱 중 이 다섯만 감사에 남긴다(기본 거부). */
@Component
class BookingTracking(tracking: AuditTracking) {
    init {
        tracking.track(Booking::class.java, listOf("course", "student", "status", "memo", "starts_at"), label = "booking")
        tracking.track(Student::class.java, listOf("name", "phone", "email", "course"), label = "student") // 엑셀 가져오기의 줄 저장이 via=import 로 남는다
    }
}
