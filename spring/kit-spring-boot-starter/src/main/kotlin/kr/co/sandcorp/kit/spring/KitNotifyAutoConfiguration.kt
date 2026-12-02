package kr.co.sandcorp.kit.spring

import jakarta.persistence.EntityManager
import jakarta.servlet.http.HttpServletRequest
import kr.co.sandcorp.kit.audit.AuditRecorder
import kr.co.sandcorp.kit.core.crypto.FernetSeal
import kr.co.sandcorp.kit.core.errors.ErrorBoundary
import kr.co.sandcorp.kit.core.events.EVENT_TOPIC
import kr.co.sandcorp.kit.core.events.EventCatalog
import kr.co.sandcorp.kit.core.events.EventDelivery
import kr.co.sandcorp.kit.core.events.EventEmitter
import kr.co.sandcorp.kit.core.events.EventOutboxHandler
import kr.co.sandcorp.kit.core.events.SubscriberRegistry
import kr.co.sandcorp.kit.core.ext.KitProperties
import kr.co.sandcorp.kit.core.ext.KitSlotResolver
import kr.co.sandcorp.kit.core.outbound.allowedOrigins
import kr.co.sandcorp.kit.core.outbox.OutboxHandlers
import kr.co.sandcorp.kit.core.outbox.OutboxService
import kr.co.sandcorp.kit.core.outbox.OutboxWorker
import kr.co.sandcorp.kit.core.tenancy.TenantService
import kr.co.sandcorp.kit.notify.NotifyDelivery
import kr.co.sandcorp.kit.notify.NotifyEvents
import kr.co.sandcorp.kit.notify.NotifyRuntime
import kr.co.sandcorp.kit.notify.NotifyService
import kr.co.sandcorp.kit.notify.NotifySettings
import kr.co.sandcorp.kit.notify.NotifySlots
import kr.co.sandcorp.kit.notify.SEND_TOPIC
import kr.co.sandcorp.kit.notify.STATUS_TOPIC
import kr.co.sandcorp.kit.notify.SolapiWebhook
import kr.co.sandcorp.kit.notify.WebhookEndpoints
import org.slf4j.LoggerFactory
import org.springframework.beans.factory.ObjectProvider
import org.springframework.beans.factory.SmartInitializingSingleton
import org.springframework.boot.autoconfigure.AutoConfiguration
import org.springframework.boot.autoconfigure.AutoConfigurationPackage
import org.springframework.boot.autoconfigure.condition.ConditionalOnMissingBean
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty
import org.springframework.boot.autoconfigure.condition.ConditionalOnWebApplication
import org.springframework.boot.context.properties.ConfigurationProperties
import org.springframework.boot.context.properties.EnableConfigurationProperties
import org.springframework.context.ApplicationEventPublisher
import org.springframework.context.SmartLifecycle
import org.springframework.context.annotation.Bean
import org.springframework.http.MediaType
import org.springframework.http.ResponseEntity
import org.springframework.transaction.PlatformTransactionManager
import org.springframework.web.bind.annotation.PathVariable
import org.springframework.web.bind.annotation.PostMapping
import org.springframework.web.bind.annotation.RequestMapping
import org.springframework.web.bind.annotation.RestController
import java.util.concurrent.atomic.AtomicBoolean

/** `sandcorp.kit.worker.*` — Outbox 워커(같은 프로세스 안 반복). 운영은 별도 프로세스를 권한다(납품 운영 템플릿). */
@ConfigurationProperties("sandcorp.kit.worker")
class KitWorkerProperties {
    var enabled: Boolean = false

    /** 빈 바퀴 뒤 쉬는 초. */
    var interval: Double = 2.0

    /** 워커 id — 기본 `<호스트>:<pid>`. */
    var id: String = ""
}

/** `sandcorp.kit.notify.*` — 알림 설정(`spec/modules/notify.md` 「설정」). `enabled=true` 가 있어야 켜진다. */
@ConfigurationProperties("sandcorp.kit.notify")
class KitNotifyProperties {
    var enabled: Boolean = false

    /** 광고 본문 끝에 붙는 수신거부 안내. */
    var adOptOut: String = ""

    /** 전화 채널이 받는 번호 종류 — 채널 값 → `"*"` → 기본 `["mobile"]`. 생략하면 `{"*": [mobile], alimtalk: [mobile, mobile_legacy]}`. */
    var acceptKinds: Map<String, List<String>>? = null

    /** 웹훅 서명 비밀을 DB 에 봉인하는 비밀 문자열 — 없으면 `sandcorp.kit.auth.key-encryption-key` 를 쓴다(환경 변수로 준다). */
    var keyEncryptionKey: String? = null

    fun toSettings(): NotifySettings = acceptKinds?.let { NotifySettings(adOptOut, it) } ?: NotifySettings(adOptOut)
}

/** 알림 사건(`notify.message.sent`·`delivered`·`failed`) — 앱이 `@EventListener` 로 받는다. 상태를 쓴 트랜잭션 안에서 나간다. */
data class NotifyMessageEvent(val name: String, val messageId: Long)

/** Outbox 조립 — 처리기 등록부·쓰기 입구·워커. 워커 반복은 `sandcorp.kit.worker.enabled=true` 일 때만 돈다. */
@AutoConfiguration(after = [KitAutoConfiguration::class])
@EnableConfigurationProperties(KitWorkerProperties::class)
class KitOutboxAutoConfiguration {
    @Bean
    @ConditionalOnMissingBean
    fun outboxHandlers(): OutboxHandlers = OutboxHandlers()

    @Bean
    @ConditionalOnMissingBean
    fun outboxService(em: EntityManager, handlers: OutboxHandlers, transactions: PlatformTransactionManager): OutboxService = OutboxService(em, handlers, transactions)

    /** 사건 발행 — 업무 트랜잭션 안에서 구독 그룹마다 Outbox 행(`core.event`) 하나. */
    @Bean
    @ConditionalOnMissingBean
    fun eventEmitter(catalog: EventCatalog, subscribers: SubscriberRegistry, outbox: OutboxService, props: KitProperties): EventEmitter =
        EventEmitter(catalog, subscribers, outbox, props.events.replayDays)

    /** `core.event` 처리기 — 워커가 구독 그룹별로 한 번씩 배달한다(처리 표로 멱등). 발행이 처리기 등록을 요구하므로 발행 입구보다 먼저 만든다. */
    @Bean
    @ConditionalOnMissingBean
    fun eventOutboxHandler(handlers: OutboxHandlers, subscribers: SubscriberRegistry, delivery: EventDelivery): EventOutboxHandler =
        EventOutboxHandler(subscribers, delivery).also { handlers.register(EVENT_TOPIC, it) }

    @Bean
    @ConditionalOnMissingBean
    fun outboxWorker(em: EntityManager, transactions: PlatformTransactionManager, handlers: OutboxHandlers, tenants: TenantService, boundary: ErrorBoundary): OutboxWorker =
        OutboxWorker(em, transactions, handlers, tenants, boundary)

    @Bean
    @ConditionalOnProperty(prefix = "sandcorp.kit.worker", name = ["enabled"], havingValue = "true")
    fun kitWorkerLoop(worker: OutboxWorker, props: KitWorkerProperties): KitWorkerLoop = KitWorkerLoop(worker, props)
}

/** 워커 반복 — 한 바퀴를 돌고(처리한 행이 없으면 [KitWorkerProperties.interval] 초 쉬고) 30초마다 박동을 쓴다. */
class KitWorkerLoop(private val worker: OutboxWorker, private val props: KitWorkerProperties) : SmartLifecycle {
    private val log = LoggerFactory.getLogger("sandcorp.kit.worker")
    private val running = AtomicBoolean(false)
    private var thread: Thread? = null

    override fun start() {
        if (!running.compareAndSet(false, true)) return
        val id = props.id.ifEmpty { worker.defaultWorkerId() }
        thread = Thread({
            var lastBeat = 0L
            while (running.get()) {
                try {
                    val now = System.currentTimeMillis()
                    if (now - lastBeat >= 30_000) {
                        worker.beat(id)
                        lastBeat = now
                    }
                    val tally = worker.runOnce(id)
                    if (tally.rows.isEmpty()) Thread.sleep((props.interval * 1000).toLong())
                } catch (_: InterruptedException) {
                    return@Thread
                } catch (error: Exception) {
                    log.error("워커 한 바퀴 실패", error)
                    runCatching { Thread.sleep((props.interval * 1000).toLong()) }
                }
            }
        }, "kit-worker").also {
            it.isDaemon = true
            it.start()
        }
    }

    override fun stop() {
        running.set(false)
        thread?.interrupt()
    }

    override fun isRunning(): Boolean = running.get()
}

/** 알림 조립 — 템플릿·메시지·수신 거부·채널 슬롯·Outbox 처리기(`notify.send`·`notify.status`)·웹훅. */
@AutoConfiguration(after = [KitAutoConfiguration::class, KitOutboxAutoConfiguration::class])
@ConditionalOnProperty(prefix = "sandcorp.kit.notify", name = ["enabled"], havingValue = "true")
@AutoConfigurationPackage(basePackages = ["kr.co.sandcorp.kit.notify"]) // 알림 엔티티를 JPA 가 읽게 한다
@EnableConfigurationProperties(KitNotifyProperties::class)
class KitNotifyAutoConfiguration {
    @Bean
    @ConditionalOnMissingBean
    fun notifyService(em: EntityManager, outbox: OutboxService, props: KitNotifyProperties): NotifyService = NotifyService(em, outbox, props.toSettings())

    @Bean
    @ConditionalOnMissingBean
    fun notifyEvents(publisher: ApplicationEventPublisher, emitter: EventEmitter, @Suppress("UNUSED_PARAMETER") handler: EventOutboxHandler): NotifyEvents = NotifyEvents { name, id ->
        publisher.publishEvent(NotifyMessageEvent(name, id)) // 같은 트랜잭션 안의 동기 수신(`@EventListener`)
        emitter.emit(name, mapOf("message" to id), aggregate = "kit_notify.Message:$id") // 구독자는 구독 그룹마다 Outbox 로 배달된다
    }

    @Bean
    @ConditionalOnMissingBean
    fun notifyDelivery(em: EntityManager, transactions: PlatformTransactionManager, outbox: OutboxService, service: NotifyService, resolver: KitSlotResolver, events: NotifyEvents): NotifyDelivery {
        NotifySlots.CHANNEL // 슬롯은 시작 때 만든다
        return NotifyDelivery(em, transactions, outbox, service, resolver, events)
    }

    /** 처리기를 등록부에 올리고 어댑터가 쓰는 바깥 자원(허용 출처)을 건다. */
    @Bean
    fun notifyHandlerRegistrar(
        handlers: OutboxHandlers, delivery: NotifyDelivery, props: KitProperties, notify: KitNotifyProperties, auth: ObjectProvider<KitAuthProperties>,
    ): SmartInitializingSingleton = SmartInitializingSingleton {
        NotifyRuntime.seal = FernetSeal(notify.keyEncryptionKey ?: auth.ifAvailable?.keyEncryptionKey)
        handlers.register(SEND_TOPIC, delivery.sendHandler)
        handlers.register(STATUS_TOPIC, delivery.statusHandler)
        NotifyRuntime.allow = { allowedOrigins(props.outbound.allow) }
    }

    @Bean
    @ConditionalOnMissingBean
    fun solapiWebhook(em: EntityManager, transactions: PlatformTransactionManager, tenants: TenantService, outbox: OutboxService, recorder: AuditRecorder): SolapiWebhook =
        SolapiWebhook(em, transactions, tenants, outbox, recorder)

    @Bean
    @ConditionalOnMissingBean
    fun webhookEndpoints(em: EntityManager, resolver: KitSlotResolver, props: KitProperties): WebhookEndpoints = WebhookEndpoints(em, resolver, props)
}

@AutoConfiguration(after = [KitNotifyAutoConfiguration::class], before = [KitWebAutoConfiguration::class])
@ConditionalOnProperty(prefix = "sandcorp.kit.notify", name = ["enabled"], havingValue = "true")
@ConditionalOnWebApplication(type = ConditionalOnWebApplication.Type.SERVLET)
class KitNotifyWebAutoConfiguration {
    @Bean
    fun kitNotifyController(webhook: SolapiWebhook): KitNotifyController = KitNotifyController(webhook)
}

/** `POST /kit/notify/webhooks/solapi/{endpoint}/` — 솔라피 결과 웹훅. 서명은 원본 본문 바이트로 검사한다. */
@CsrfExempt("대행사가 부르는 웹훅 — 세션 쿠키 없이 서명(`X-Solapi-Signature`)이 자격이다")
@RestController
@RequestMapping("/kit/notify/webhooks")
class KitNotifyController(private val webhook: SolapiWebhook) {
    @PostMapping("/solapi/{endpoint}/")
    fun solapi(@PathVariable endpoint: String, request: HttpServletRequest): ResponseEntity<Map<String, Any>> {
        val headers = request.headerNames.toList().associate { it.lowercase() to request.getHeader(it) }
        val answer = webhook.handle(endpoint, headers, request.inputStream.readNBytes(MAX_WEBHOOK_BODY))
        return ResponseEntity.status(answer.status).contentType(MediaType.APPLICATION_JSON).body(answer.body)
    }

    private companion object {
        const val MAX_WEBHOOK_BODY = 1 shl 20
    }
}
