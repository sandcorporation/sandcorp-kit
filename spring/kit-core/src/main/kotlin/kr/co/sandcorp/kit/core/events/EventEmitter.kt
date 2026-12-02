package kr.co.sandcorp.kit.core.events

import kr.co.sandcorp.kit.core.clock.KitClock
import kr.co.sandcorp.kit.core.errors.KitConfigError
import kr.co.sandcorp.kit.core.errors.Rejected
import kr.co.sandcorp.kit.core.ids.Ulid
import kr.co.sandcorp.kit.core.outbox.Outbox
import kr.co.sandcorp.kit.core.outbox.OutboxHandler
import kr.co.sandcorp.kit.core.outbox.OutboxService
import kr.co.sandcorp.kit.core.outbox.Seen
import kr.co.sandcorp.kit.core.tenancy.TenantRuntime
import org.slf4j.LoggerFactory
import java.time.Instant

/** 구독 배달 Outbox topic(`spec/modules/core.md` 「구독」). 행의 payload 는 `{envelope, group}`, `idempotency_key` 는 `event_key`. */
const val EVENT_TOPIC = "core.event"

/** 봉투를 Outbox payload 로 — 시각은 ISO-8601 문자열, 칸 이름은 Django 판과 같다. */
fun EventEnvelope.toMap(): Map<String, Any?> = linkedMapOf(
    "event_id" to eventId, "source" to source, "name" to name, "tenant_id" to tenantId, "aggregate" to aggregate,
    "occurred_at" to occurredAt.toString(), "received_at" to receivedAt.toString(), "deadline_basis" to deadlineBasis.wire,
    "schema_version" to schemaVersion, "payload" to payload, "actor" to actor?.let { linkedMapOf("sub" to it.sub, "kind" to it.kind, "via" to it.via) },
)

@Suppress("UNCHECKED_CAST")
fun envelopeFromMap(map: Map<String, Any?>): EventEnvelope = EventEnvelope(
    eventId = map["event_id"] as String,
    source = map["source"] as String,
    name = map["name"] as String,
    tenantId = map["tenant_id"] as String?,
    aggregate = map["aggregate"] as String?,
    occurredAt = Instant.parse(map["occurred_at"] as String),
    receivedAt = Instant.parse(map["received_at"] as String),
    deadlineBasis = DeadlineBasis.entries.first { it.wire == map["deadline_basis"] },
    schemaVersion = (map["schema_version"] as? Number)?.toInt() ?: 1,
    payload = (map["payload"] as? Map<String, Any?>).orEmpty(),
    actor = (map["actor"] as? Map<String, Any?>)?.let { EventActor(it["sub"] as String, it["kind"] as String, it["via"] as String) },
)

/**
 * 사건 발행 — 업무 트랜잭션 안에서 부른다(롤백되면 행도 없다). 구독 그룹마다 Outbox 행 하나(topic [EVENT_TOPIC], `idempotency_key` = `event_key`).
 * 구독자가 없으면 행 0. 테넌트는 지금 문맥(없으면 전역). 바깥 사건(웹훅)은 `source="<어댑터>:<계정 ID>"`·`eventId`(바깥 id)·`occurredAt` 을 준다.
 * 동기 신호(Django 의 `signal`)는 이 판에서 Spring 이벤트(`@EventListener`)가 맡으므로 부르는 쪽이 따로 낸다.
 */
class EventEmitter(
    private val catalog: EventCatalog,
    private val subscribers: SubscriberRegistry,
    private val outbox: OutboxService,
    private val replayDays: Int = DEFAULT_REPLAY_DAYS,
) {
    fun emit(
        name: String,
        payload: Map<String, Any?>,
        aggregate: String? = null,
        tenantId: String? = TenantRuntime.currentOrNull()?.id,
        actor: EventActor? = null,
        source: String = KIT_SOURCE,
        eventId: String? = null,
        occurredAt: Instant? = null,
        stableOccurredAt: Boolean = false,
    ): EventEnvelope {
        catalog.requireKnown(name)
        val external = source != KIT_SOURCE
        if (external && eventId.isNullOrEmpty()) throw KitConfigError("바깥 사건은 event_id(바깥 id)가 필요하다")
        val received = KitClock.now()
        val envelope = EventEnvelope(
            eventId = eventId ?: Ulid.next(), source = source, name = name, tenantId = tenantId, aggregate = aggregate,
            occurredAt = if (external) occurredAt ?: received else received, receivedAt = received,
            deadlineBasis = if (!external || stableOccurredAt) DeadlineBasis.OCCURRED_AT else DeadlineBasis.RECEIVED_AT,
            payload = payload, actor = actor,
        )
        checkDeadline(envelope, received, replayDays)
        val map = envelope.toMap()
        for (group in subscribers.groupsFor(name)) {
            outbox.enqueue(EVENT_TOPIC, mapOf("envelope" to map, "group" to group), idempotencyKey = envelope.key(group), tenantId = tenantId)
        }
        return envelope
    }
}

/**
 * Outbox topic [EVENT_TOPIC] 처리기 — 워커가 행마다 부른다. 처리 표([ProcessedEvent])로 구독자를 정확히 한 번만 부르고, 구독자 예외는
 * 처리 표 행까지 되돌려 재시도에서 다시 부른다. 수신 기한 밖 사건은 [EventTooOld]([Rejected] → 행 `dead`).
 */
class EventOutboxHandler(private val subscribers: SubscriberRegistry, private val delivery: EventDelivery) : OutboxHandler {
    private val log = LoggerFactory.getLogger("sandcorp.kit.events")

    @Suppress("UNCHECKED_CAST")
    private fun unpack(row: Outbox): Pair<EventEnvelope, String> =
        envelopeFromMap(row.payload["envelope"] as Map<String, Any?>) to (row.payload["group"] as String)

    override fun send(row: Outbox) {
        val (envelope, group) = unpack(row)
        val found = subscribers[envelope.name, group] ?: throw Rejected("구독이 없다: ${envelope.name} / $group")
        if (delivery.deliver(envelope, group) { found.invoke(it) } == EventDelivery.Result.ALREADY_PROCESSED) {
            log.info("구독 배달 {}: 이미 처리됨({})", row.id, row.idempotencyKey)
        }
    }

    /** 임대가 끝난 행 — 처리 표에 같은 키가 있으면 끝(구독자를 다시 부르지 않는다). */
    override fun lookup(row: Outbox): Seen {
        val (envelope, group) = unpack(row)
        return if (delivery.processed(envelope, group)) Seen.DONE else Seen.NOT_FOUND
    }

    override fun failed(row: Outbox, error: String) {
        log.error("구독 배달 {}({}) 실패: {}", row.id, row.idempotencyKey, error)
    }
}
