package kr.co.sandcorp.kit.example.booking

import jakarta.persistence.EntityManager
import kr.co.sandcorp.kit.core.clock.KitClock
import kr.co.sandcorp.kit.core.phone.InvalidPhone
import kr.co.sandcorp.kit.core.phone.parsePhone
import kr.co.sandcorp.kit.notify.ChannelKind
import kr.co.sandcorp.kit.notify.KakaoStatus
import kr.co.sandcorp.kit.notify.Message
import kr.co.sandcorp.kit.notify.MessageNotQueued
import kr.co.sandcorp.kit.notify.MessageStatus
import kr.co.sandcorp.kit.notify.NotifyService
import kr.co.sandcorp.kit.notify.Related
import kr.co.sandcorp.kit.notify.Template
import org.springframework.stereotype.Component
import java.time.Duration
import java.time.Instant
import java.time.ZoneId
import java.time.format.DateTimeFormatter

/** 예약 알림(`spec/modules/notify.md` 「데모」) — 확정 메일과 시작 24시간 전 알림톡. 모두 호출한 쪽 트랜잭션 안에서 쌓는다. */
@Component
class BookingNotifications(private val notify: NotifyService, private val em: EntityManager) {
    private val seoul = ZoneId.of("Asia/Seoul")
    private val whenFormat = DateTimeFormatter.ofPattern("M월 d일 HH:mm").withZone(seoul)

    /** 지금 테넌트(학원)에 데모 템플릿을 만든다(없을 때만) — 학원을 만들 때 부른다. */
    fun installTemplates() {
        installInquiryTemplate()
        installAutomationTemplates()
        install(Template(key = CONFIRMED, channel = ChannelKind.EMAIL, subject = "예약이 확정되었습니다", body = "#{student} 님, #{course} 수업 예약이 확정되었습니다."))
        install(
            Template(
                key = REMINDER, channel = ChannelKind.ALIMTALK, body = "#{student} 님, #{course} 수업이 #{when}에 있습니다.", kakaoTemplateCode = "BOOKING_REMINDER", kakaoStatus = KakaoStatus.APPROVED,
                fallbackTemplate = "#{student} 님, 내일 #{course} 수업이 있습니다",
            ),
        )
    }

    /** 문의 답장 메일 템플릿 — 본문은 승인된 답장 그대로(`#{body}`). */
    fun installInquiryTemplate() = install(Template(key = "inquiry.reply", channel = ChannelKind.EMAIL, subject = "문의 답장", body = "#{body}"))

    /** 미납 독촉·결석 연락 메일 템플릿 — 규칙 초안을 사람이 승인한 뒤 나간다(본문은 승인된 초안). */
    fun installAutomationTemplates() {
        install(Template(key = UNPAID_REMINDER, channel = ChannelKind.EMAIL, subject = "#{course} 수강료 안내", body = "#{student} 님,\n\n#{body}"))
        install(Template(key = ABSENT_CONTACT, channel = ChannelKind.EMAIL, subject = "#{course} 결석 안내", body = "#{student} 님,\n\n#{body}"))
    }

    private fun install(template: Template) {
        val exists = em.createQuery("select count(t) from Template t where t.key = :k", Long::class.javaObjectType).setParameter("k", template.key).singleResult > 0
        if (!exists) em.persist(template)
    }

    /** 예약이 확정으로 바뀌었다 — 수강생에게 확정 메일(메일이 없으면 건너뛴다). 확정이 거부·롤백되면 메일도 없다. */
    fun confirmed(booking: Booking) {
        val student = booking.student ?: return
        if (student.email.isEmpty()) return
        notify.send(CONFIRMED, student.email, mapOf("student" to student.name, "course" to booking.course?.name.orEmpty()), related = related(booking))
    }

    /**
     * 시작 24시간 전 알림톡 한 통을 예약한다. 시작 시각을 옮기면 예약도 옮기고, 예약 취소·시간 지우기면 알림을 취소한다.
     * 이미 나간 뒤 시간을 바꾸면 새 시각으로 한 통 더.
     */
    fun syncReminder(booking: Booking) {
        val related = related(booking)
        val existing = em.createQuery(
            "select m from Message m where m.relatedType = :t and m.relatedId = :i and m.template.key = :k and m.fallbackOf is null order by m.id desc", Message::class.java,
        ).setParameter("t", related.type).setParameter("i", related.id).setParameter("k", REMINDER).setMaxResults(1).resultList.firstOrNull()
        val startsAt = booking.startsAt
        val wanted: Instant? = if (booking.status == BookingStatus.CONFIRMED && startsAt != null) startsAt.minus(Duration.ofHours(24)) else null
        if (wanted == null) {
            if (existing != null && existing.status == MessageStatus.QUEUED) runCatching { notify.cancel(existing) }.onFailure { if (it !is MessageNotQueued) throw it }
            return
        }
        if (existing != null && existing.status == MessageStatus.QUEUED) {
            if (existing.dueAt != wanted) notify.reschedule(existing, wanted)
            return
        }
        if (existing != null && existing.dueAt == wanted) return // 이미 그 시각으로 나갔다
        val student = booking.student ?: return
        val phone = runCatching { parsePhone(student.phone).canonical }.getOrElse { if (it is InvalidPhone) return else throw it }
        notify.send(
            REMINDER, phone, mapOf("student" to student.name, "course" to booking.course?.name.orEmpty(), "when" to whenFormat.format(startsAt)),
            dueAt = if (wanted.isBefore(KitClock.now())) KitClock.now() else wanted, related = related, idempotencyKey = "reminder:${booking.id}:${wanted.epochSecond}",
        )
    }

    private fun related(booking: Booking) = Related("booking.booking", booking.id.toString())

    companion object {
        const val CONFIRMED = "booking.confirmed"
        const val REMINDER = "booking.reminder"
    }
}
