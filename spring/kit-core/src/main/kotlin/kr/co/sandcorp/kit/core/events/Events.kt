package kr.co.sandcorp.kit.core.events

import kr.co.sandcorp.kit.core.errors.KitConfigError
import kr.co.sandcorp.kit.core.errors.Rejected
import java.net.URLEncoder
import java.security.MessageDigest
import java.time.Duration
import java.time.Instant

// 이벤트 구독 멱등(M0.2 ⑤, spec/modules/core.md 「구독」) — 카탈로그·멱등 키·봉투·수신 기한.
// 발행(`emit` → Outbox 행)은 Outbox 워커(S05)가 얹는다. 배달 한 건(처리 표·효과 가드)은 [EventDelivery].

const val KIT_SOURCE = "kit"
const val EVENT_KEY_VERSION = "v1"
const val PROCESSED_UNIQUE_KEY = "kit_core_processedevent_key"
const val DEFAULT_REPLAY_DAYS = 400

private val GROUP = Regex("[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)+")

/** `spec/events.md` 의 키트 이벤트 11개. */
val KIT_EVENTS: List<String> = listOf(
    "perm.role.changed", "notify.message.sent", "notify.message.failed", "notify.message.delivered", "jobs.run.failed",
    "ai.run.completed", "ai.proposal.created", "ai.proposal.decided", "ai.proposal.executed", "ai.rule.toggled", "sheets.import.committed",
)

/** 수신 기한(`EVENTS.REPLAY_DAYS`) 밖 사건 — `emit`·배달·재큐가 거부한다. */
class EventTooOld(message: String = "") : Rejected(message.ifEmpty { "수신 기한 밖 사건" }) {
    override val defaultCode: String get() = "event_too_old"
}

fun validGroup(group: String): Boolean = GROUP.matches(group)

/** 이벤트 이름 목록 — 키트 11개 + 앱이 [declare] 로 더한 것. */
class EventCatalog {
    private val names = LinkedHashSet(KIT_EVENTS)

    /** 앱 이벤트 이름을 더한다(`<모듈>.<대상>.<과거형>`). 겹치면 설정 오류. */
    @Synchronized
    fun declare(name: String): String {
        if (!GROUP.matches(name) || name.count { it == '.' } < 2) throw KitConfigError("이벤트 이름은 `<모듈>.<대상>.<과거형>`: '$name'")
        if (!names.add(name)) throw KitConfigError("이벤트 이름이 겹친다: '$name'")
        return name
    }

    @Synchronized
    operator fun contains(name: String): Boolean = name in names

    fun requireKnown(name: String) {
        if (name !in this) throw KitConfigError("spec/events.md 에 없는 이벤트: '$name'")
    }
}

private fun field(value: String): String = if ('%' in value || '|' in value) URLEncoder.encode(value, Charsets.UTF_8).replace("+", "%20").replace("*", "%2A").replace("%7E", "~") else value

/**
 * 멱등 키 `(tenant, source, name, group, event_id)` 의 정규 직렬화 SHA-256(16진 64자).
 *
 * `"v1|tenant|source|name|group|event_id"` — 각 칸의 `%`·`|` 는 퍼센트 인코딩, 전역 사건의 tenant 는 `-`. NULL 을 키에 두지 않는다.
 */
fun eventKey(tenantId: String?, source: String, name: String, group: String, eventId: String): String =
    serializeEventKey(tenantId, source, name, group, eventId).let { text ->
        MessageDigest.getInstance("SHA-256").digest(text.toByteArray(Charsets.UTF_8)).joinToString("") { "%02x".format(it) }
    }

fun serializeEventKey(tenantId: String?, source: String, name: String, group: String, eventId: String): String =
    listOf(EVENT_KEY_VERSION, tenantId?.let(::field) ?: "-", field(source), field(name), field(group), field(eventId)).joinToString("|")

/** 사건을 낸 주체 — `sub`·`kind`·`via`. */
data class EventActor(val sub: String, val kind: String, val via: String)

enum class DeadlineBasis(val wire: String) { OCCURRED_AT("occurred_at"), RECEIVED_AT("received_at") }

/** 구독자가 받는 봉투. [payload] 는 id 만(개인정보 원문 없음). */
data class EventEnvelope(
    val eventId: String,
    val source: String,
    val name: String,
    val tenantId: String?,
    val aggregate: String?,
    val occurredAt: Instant,
    val receivedAt: Instant,
    val deadlineBasis: DeadlineBasis,
    val schemaVersion: Int = 1,
    val payload: Map<String, Any?> = emptyMap(),
    val actor: EventActor? = null,
) {
    /** 수신 기한의 기준 시각. */
    val deadlineAt: Instant get() = if (deadlineBasis == DeadlineBasis.OCCURRED_AT) occurredAt else receivedAt

    fun key(group: String): String = eventKey(tenantId, source, name, group, eventId)
}

/** 기준 시각이 `now − replayDays` 보다 오래됐으면 [EventTooOld](경계 정각은 받는다). */
fun checkDeadline(envelope: EventEnvelope, now: Instant, replayDays: Int = DEFAULT_REPLAY_DAYS) {
    val limit = now.minus(Duration.ofDays(replayDays.toLong()))
    if (envelope.deadlineAt.isBefore(limit)) throw EventTooOld("수신 기한(${replayDays}일) 밖 사건: ${envelope.name}")
}
