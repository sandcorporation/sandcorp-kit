package kr.co.sandcorp.kit.example

import jakarta.persistence.EntityManager
import kr.co.sandcorp.kit.audit.AuditContexts
import kr.co.sandcorp.kit.core.clock.FixedClock
import kr.co.sandcorp.kit.core.clock.KitClock
import kr.co.sandcorp.kit.core.errors.Rejected
import kr.co.sandcorp.kit.core.errors.Transient
import kr.co.sandcorp.kit.core.ext.AccountRef
import kr.co.sandcorp.kit.core.ext.KitSlotResolver
import kr.co.sandcorp.kit.core.outbox.OutboxWorker
import kr.co.sandcorp.kit.core.tenancy.Membership
import kr.co.sandcorp.kit.core.tenancy.Principal
import kr.co.sandcorp.kit.core.tenancy.PrincipalKind
import kr.co.sandcorp.kit.core.tenancy.TenantRef
import kr.co.sandcorp.kit.core.tenancy.TenantRuntime
import kr.co.sandcorp.kit.core.tenancy.TenantService
import kr.co.sandcorp.kit.core.tenancy.Via
import kr.co.sandcorp.kit.example.booking.Booking
import kr.co.sandcorp.kit.example.booking.BookingNotifications
import kr.co.sandcorp.kit.example.booking.BookingService
import kr.co.sandcorp.kit.example.booking.Course
import kr.co.sandcorp.kit.example.booking.Student
import kr.co.sandcorp.kit.example.booking.updateFields
import kr.co.sandcorp.kit.notify.ChannelKind
import kr.co.sandcorp.kit.notify.FakeChannel
import kr.co.sandcorp.kit.notify.Message
import kr.co.sandcorp.kit.notify.MessageStatus
import kr.co.sandcorp.kit.notify.NotifySlots
import kr.co.sandcorp.kit.notify.SimulatedCrash
import kr.co.sandcorp.kit.perm.Role
import kr.co.sandcorp.kit.perm.RoleAssignment
import org.junit.jupiter.api.AfterEach
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.BeforeEach
import org.junit.jupiter.api.Test
import org.junit.jupiter.api.assertThrows
import org.springframework.beans.factory.annotation.Autowired
import org.springframework.boot.test.context.SpringBootTest
import org.springframework.boot.webmvc.test.autoconfigure.AutoConfigureMockMvc
import org.springframework.http.MediaType
import org.springframework.jdbc.core.JdbcTemplate
import org.springframework.test.web.servlet.MockMvc
import org.springframework.test.web.servlet.ResultActions
import org.springframework.test.web.servlet.request.MockMvcRequestBuilders.patch
import org.springframework.test.web.servlet.result.MockMvcResultMatchers.status
import org.springframework.transaction.PlatformTransactionManager
import org.springframework.transaction.support.TransactionTemplate
import java.time.Duration
import java.time.Instant

/**
 * S05 시나리오(`spec/modules/notify.md` 「데모」) — 예약을 확정하면 같은 트랜잭션에 확정 메일이 쌓이고, 요청 프로세스가 커밋 직후 죽어도 다음 워커가
 * 보내며, SMTP 일시 장애는 1분 뒤 재처리로 1통이 나간다. 확정된 예약은 시작 24시간 전 알림톡을 예약하고, 알림톡이 실패하면 문자 한 통으로 대체한다.
 */
@SpringBootTest(properties = ["sandcorp.kit.testing=true"])
@AutoConfigureMockMvc
class NotifyScenarioTest {
    @Autowired lateinit var mvc: MockMvc

    @Autowired lateinit var em: EntityManager

    @Autowired lateinit var transactions: PlatformTransactionManager

    @Autowired lateinit var tenants: TenantService

    @Autowired lateinit var jdbc: JdbcTemplate

    @Autowired lateinit var worker: OutboxWorker

    @Autowired lateinit var resolver: KitSlotResolver

    @Autowired lateinit var notifications: BookingNotifications

    @Autowired lateinit var bookings: BookingService

    private val start: Instant = Instant.parse("2026-03-02T00:00:00Z")
    private val lesson: Instant = Instant.parse("2026-03-05T09:00:00Z")
    private lateinit var hanbit: TenantRef
    private var bookingId = 0L

    private fun tx(block: () -> Unit) = TransactionTemplate(transactions).executeWithoutResult { block() }

    private fun clean() {
        listOf(
            "kit_notify_message", "kit_notify_template", "kit_notify_optout", "kit_notify_webhookendpoint", "kit_core_outbox",
            "kit_audit_event", "kit_audit_chain_head", "booking_booking", "booking_student", "booking_course", "kit_perm_roleassignment", "kit_core_membership",
        ).forEach { jdbc.update("delete from $it") }
        jdbc.update("delete from kit_perm_role where tenant_id is not null")
        jdbc.update("delete from kit_core_tenant where slug = 'notify-hanbit'")
    }

    @BeforeEach
    fun seed() {
        clean()
        hanbit = tenants.create("notify-hanbit", "한빛 수학학원").ref()
        val manager = tenants.addMembership(hanbit.id, "manager")
        tx {
            val role = em.createQuery("select r from Role r where r.key = :k and r.tenantId is null", Role::class.java).setParameter("k", "admin").singleResult
            em.persist(RoleAssignment(null, manager.id!!, role.id!!, null, KitClock.now()))
        }
        TenantRuntime.with(hanbit) {
            tx {
                notifications.installTemplates()
                val course = Course(name = "수학 1반", instructor = em.find(Membership::class.java, manager.id)).also { em.persist(it) }
                val student = Student(name = "가상 학생 김", phone = "010-0000-1234", email = "kim@example.com").also { em.persist(it) }
                bookingId = Booking(course = course, student = student, startsAt = lesson).also { em.persist(it) }.id!!
            }
        }
    }

    @AfterEach
    fun reset() {
        TenantRuntime.reset()
        clean()
    }

    private fun channel(): FakeChannel = FakeChannel(emptyMap(), AccountRef(NotifySlots.NAME, "fake", "default", "default")).also { it.numbered = true }

    private fun confirm(user: String = "manager"): ResultActions =
        mvc.perform(patch("/api/bookings/$bookingId").header("X-Demo-User", user).header("X-Tenant", "notify-hanbit").contentType(MediaType.APPLICATION_JSON).content("""{"status":"confirmed"}"""))

    private fun principal() = Principal("kit:session", "manager", PrincipalKind.USER, Via.WEB, userId = "manager", tenantId = hanbit.id, scopes = setOf("booking.*", "role.*"), display = "manager")

    private fun messages(): List<Message> = TenantRuntime.with(hanbit) {
        TransactionTemplate(transactions).execute { em.createQuery("select m from Message m order by m.id", Message::class.java).resultList.onEach { it.template?.key } }!!
    }

    private fun rows(topic: String) = jdbc.queryForList("select status, due_at from kit_core_outbox where topic = ? order by due_at", topic)

    private fun <T> clock(block: (FixedClock) -> T): T = KitClock.fixed(start) { clock -> block(clock) }

    private fun FixedClock.advanceMs(ms: Long) {
        at = at.plusMillis(ms)
    }

    @Test
    fun `워커는 호출자의 트랜잭션에 합류하지 않는다 — 바깥이 되돌려져도 보낸 결과는 남는다`() = clock {
        val fake = channel()
        NotifySlots.CHANNEL.override(mapOf("email" to fake, "alimtalk" to fake, "sms" to fake, "lms" to fake), resolver).use {
            confirm().andExpect(status().isOk)
            TransactionTemplate(transactions).executeWithoutResult { outer ->
                worker.runOnce("w-outer")
                outer.setRollbackOnly()
            }
            assertEquals(1, fake.sent.count { it.channel == ChannelKind.EMAIL })
            assertEquals(MessageStatus.ACCEPTED, messages().single { it.template?.key == BookingNotifications.CONFIRMED }.status)
        }
    }

    @Test
    fun `확정하면 같은 트랜잭션에 확정 메일이 쌓이고 워커가 한 통 보낸다`() = clock {
        val fake = channel()
        NotifySlots.CHANNEL.override(mapOf("email" to fake, "alimtalk" to fake, "sms" to fake, "lms" to fake), resolver).use {
            confirm().andExpect(status().isOk)
            val mail = messages().single { it.template?.key == BookingNotifications.CONFIRMED }
            assertEquals(MessageStatus.QUEUED, mail.status)
            assertEquals(ChannelKind.EMAIL, mail.channel)
            assertEquals("kim@example.com", mail.recipient)
            assertEquals(0, fake.sent.size)
            worker.runOnce("w1")
            assertEquals(listOf("예약이 확정되었습니다"), fake.sent.filter { it.channel == ChannelKind.EMAIL }.map { it.subject })
            assertEquals("가상 학생 김 님, 수학 1반 수업 예약이 확정되었습니다.", fake.sent.first { it.channel == ChannelKind.EMAIL }.body)
        }
    }

    @Test
    fun `확정이 거부되면 메일도 없다`() = clock {
        val fake = channel()
        NotifySlots.CHANNEL.override(mapOf("email" to fake, "alimtalk" to fake, "sms" to fake), resolver).use {
            mvc.perform(patch("/api/bookings/$bookingId").header("X-Demo-User", "nobody").header("X-Tenant", "notify-hanbit").contentType(MediaType.APPLICATION_JSON).content("""{"status":"confirmed"}"""))
                .andReturn().response.status.let { assertTrue(it in 400..499, "거부돼야 한다: $it") }
            assertEquals(0, messages().size)
            assertEquals(0, rows("notify.send").size)
        }
    }

    @Test
    fun `메일이 없는 학생은 건너뛰고 알림톡만 예약한다`() = clock {
        jdbc.update("update booking_student set email = ''")
        val fake = channel()
        NotifySlots.CHANNEL.override(mapOf("email" to fake, "alimtalk" to fake, "sms" to fake), resolver).use {
            confirm().andExpect(status().isOk)
            assertEquals(listOf(BookingNotifications.REMINDER), messages().map { it.template?.key })
        }
    }

    @Test
    fun `요청 프로세스가 커밋 직후 죽어도 다음 워커가 보낸다`() = clock { clock ->
        val fake = channel().also { it.crashAfterSend = 1 }
        NotifySlots.CHANNEL.override(mapOf("email" to fake, "alimtalk" to fake, "sms" to fake), resolver).use {
            confirm().andExpect(status().isOk)
            assertThrows<SimulatedCrash> { worker.runOnce("w1") } // 보낸 뒤 완료 기록 전에 죽음
            clock.advanceMs(5 * 60_000 + 1)
            worker.runOnce("w2")
            assertEquals(1, fake.sent.count { it.channel == ChannelKind.EMAIL }) // 다시 보내지 않는다
            assertEquals(MessageStatus.ACCEPTED, messages().single { it.template?.key == BookingNotifications.CONFIRMED }.status)
        }
    }

    @Test
    fun `SMTP 일시 장애는 1분 뒤 재처리로 한 통`() = clock { clock ->
        val fake = channel().also { it.fail += Transient("연결 끊김") }
        NotifySlots.CHANNEL.override(mapOf("email" to fake, "alimtalk" to fake, "sms" to fake), resolver).use {
            confirm().andExpect(status().isOk)
            worker.runOnce("w1")
            assertEquals(0, fake.sent.size)
            assertEquals(MessageStatus.QUEUED, messages().single { it.template?.key == BookingNotifications.CONFIRMED }.status)
            clock.advanceMs(60_000)
            worker.runOnce("w1")
            assertEquals(1, fake.sent.count { it.channel == ChannelKind.EMAIL })
        }
    }

    @Test
    fun `알림톡은 시작 24시간 전으로 한 통 예약되고 시간을 옮기면 같이 옮기며 취소하면 취소된다`() = clock { clock ->
        val fake = channel()
        NotifySlots.CHANNEL.override(mapOf("email" to fake, "alimtalk" to fake, "sms" to fake, "lms" to fake), resolver).use {
            confirm().andExpect(status().isOk)
            val reminder = { messages().single { it.template?.key == BookingNotifications.REMINDER } }
            assertEquals(lesson.minus(Duration.ofHours(24)), reminder().dueAt)
            val moved = lesson.plus(Duration.ofDays(1))
            TenantRuntime.with(hanbit) { AuditContexts.with(principal()) { bookings.updateFields(principal(), bookingId, mapOf("starts_at" to moved)) } }
            assertEquals(1, messages().count { it.template?.key == BookingNotifications.REMINDER })
            assertEquals(moved.minus(Duration.ofHours(24)), reminder().dueAt)
            TenantRuntime.with(hanbit) { AuditContexts.with(principal()) { bookings.updateFields(principal(), bookingId, mapOf("starts_at" to null)) } }
            assertEquals(MessageStatus.CANCELLED, reminder().status)
            assertTrue(fake.sent.none { it.channel == ChannelKind.ALIMTALK })
            clock.advanceMs(0)
        }
    }

    @Test
    fun `알림톡이 실패하면 문자 한 통으로 대체한다`() = clock { clock ->
        val fake = channel().also { it.fail += Rejected("카카오 미사용자") }
        NotifySlots.CHANNEL.override(mapOf("email" to fake, "alimtalk" to fake, "sms" to fake, "lms" to fake), resolver).use {
            jdbc.update("update booking_student set email = ''")
            confirm().andExpect(status().isOk)
            clock.at = lesson.minus(Duration.ofHours(24)).plusSeconds(1)
            worker.runOnce("w1")
            worker.runOnce("w1")
            val all = messages()
            assertEquals(listOf(MessageStatus.FAILED, MessageStatus.ACCEPTED), all.map { it.status })
            assertEquals(ChannelKind.SMS, all[1].channel)
            assertEquals("가상 학생 김 님, 내일 수학 1반 수업이 있습니다", all[1].body)
            assertEquals(listOf(ChannelKind.SMS), fake.sent.map { it.channel })
        }
    }
}
