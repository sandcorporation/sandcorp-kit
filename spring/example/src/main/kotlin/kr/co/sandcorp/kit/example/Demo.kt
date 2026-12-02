package kr.co.sandcorp.kit.example

import jakarta.persistence.Column
import jakarta.persistence.Entity
import jakarta.persistence.EntityManager
import jakarta.persistence.GeneratedValue
import jakarta.persistence.Id
import kr.co.sandcorp.kit.core.clock.KitClock
import kr.co.sandcorp.kit.core.errors.Rejected
import kr.co.sandcorp.kit.core.events.DeadlineBasis
import kr.co.sandcorp.kit.core.events.EventDelivery
import kr.co.sandcorp.kit.core.events.EventEnvelope
import kr.co.sandcorp.kit.core.events.KitSubscriber
import kr.co.sandcorp.kit.core.events.SubscriberRegistry
import kr.co.sandcorp.kit.core.ids.Ulid
import kr.co.sandcorp.kit.core.ops.OpsDeclarations
import kr.co.sandcorp.kit.core.ops.OpsInt
import kr.co.sandcorp.kit.core.ops.OpsScope
import kr.co.sandcorp.kit.core.ops.OpsSettingsService
import kr.co.sandcorp.kit.core.phone.parsePhone
import kr.co.sandcorp.kit.spring.OutboundGate
import org.springframework.context.annotation.Bean
import org.springframework.context.annotation.Configuration
import org.springframework.stereotype.Component
import org.springframework.transaction.annotation.Transactional
import org.springframework.web.bind.annotation.GetMapping
import org.springframework.web.bind.annotation.PathVariable
import org.springframework.web.bind.annotation.PostMapping
import org.springframework.web.bind.annotation.RequestMapping
import org.springframework.web.bind.annotation.RestController

/** 환영 기록 — 구독자가 DB 에 쓰는 것(구독자 효과는 DB 쓰기와 follow_up 뿐). */
@Entity
@jakarta.persistence.Table(name = "welcome_log")
class WelcomeLog(
    @Id @GeneratedValue(strategy = jakarta.persistence.GenerationType.IDENTITY) var id: Long? = null,
    @Column(name = "event_id", nullable = false) var eventId: String = "",
)

@Component
class WelcomeSubscribers(private val em: EntityManager) {
    @KitSubscriber("sheets.import.committed", "demo.welcome_students")
    fun welcome(event: EventEnvelope) {
        em.persist(WelcomeLog(eventId = event.eventId))
    }
}

@Configuration
class DemoSettings {
    /** 예약 취소 마감(시간) — 테넌트별로 바꿀 수 있는 운영 설정. */
    @Bean
    fun cancelHours(declarations: OpsDeclarations) = declarations.declare("booking.cancel_hours", OpsInt(0, 72), 24L, OpsScope.TENANT, "예약 취소 마감(시간)")
}

@RestController
@RequestMapping
class DemoController(
    private val ops: OpsSettingsService,
    private val cancelHours: kr.co.sandcorp.kit.core.ops.OpsSetting<Long>,
    private val registry: SubscriberRegistry,
    private val delivery: EventDelivery,
    private val gate: OutboundGate,
    private val em: EntityManager,
) {
    @GetMapping("/healthz")
    fun healthz(): Map<String, String> = mapOf("status" to "ok")

    @GetMapping("/demo/cancel-hours")
    fun cancelHours(): Map<String, Any> = mapOf("hours" to ops.get(cancelHours))

    /** 가져오기 확정 사건 하나를 구독 그룹마다 한 번 배달한다(Outbox 발행은 알림 티켓이 얹는다). */
    @PostMapping("/demo/import-committed/{eventId}")
    fun importCommitted(@PathVariable eventId: String): Map<String, Any> {
        val now = KitClock.now()
        val envelope = EventEnvelope(eventId, "kit", "sheets.import.committed", null, null, now, now, DeadlineBasis.OCCURRED_AT)
        val results = registry.forEvent(envelope.name).associate { it.group to delivery.deliver(envelope, it.group, it::invoke).name }
        return mapOf("deliveries" to results)
    }

    @GetMapping("/demo/welcome-count")
    @Transactional(readOnly = true)
    fun welcomeCount(): Map<String, Long> = mapOf("count" to em.createQuery("select count(w) from WelcomeLog w", Long::class.javaObjectType).singleResult)

    @GetMapping("/demo/phone/{text}")
    fun phone(@PathVariable text: String): Map<String, String> = parsePhone(text).let { mapOf("canonical" to it.canonical, "formatted" to it.formatted(), "masked" to it.masked()) }

    /** 바깥 입력 주소 가져오기 — 사설 주소는 연결 전에 거부된다. */
    @GetMapping("/demo/fetch")
    fun fetch(@org.springframework.web.bind.annotation.RequestParam url: String): Map<String, Any> =
        gate.public().fetch(url).let { mapOf("status" to it.status) }

    @GetMapping("/demo/rejected")
    fun rejected(): Nothing = throw Rejected("예약할 수 없는 시간이다", fields = mapOf("starts_at" to listOf("past")))
}
