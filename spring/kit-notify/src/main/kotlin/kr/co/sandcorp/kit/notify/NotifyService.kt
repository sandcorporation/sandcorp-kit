package kr.co.sandcorp.kit.notify

import jakarta.persistence.EntityManager
import kr.co.sandcorp.kit.core.clock.KitClock
import kr.co.sandcorp.kit.core.errors.Conflict
import kr.co.sandcorp.kit.core.errors.InvalidArgs
import kr.co.sandcorp.kit.core.phone.InvalidPhone
import kr.co.sandcorp.kit.core.errors.NotFound
import kr.co.sandcorp.kit.core.outbox.Outbox
import kr.co.sandcorp.kit.core.outbox.OutboxService
import kr.co.sandcorp.kit.core.phone.PhoneNumber
import kr.co.sandcorp.kit.core.phone.parsePhone
import java.security.MessageDigest
import java.time.Instant
import java.time.ZoneId

const val SEND_TOPIC = "notify.send"
const val STATUS_TOPIC = "notify.status"

private val SEOUL: ZoneId = ZoneId.of("Asia/Seoul")
private val VAR = Regex("#\\{([^{}]+)}")

/** 운영 설정(`sandcorp.kit.notify.*`). */
data class NotifySettings(
    /** 광고 본문 끝에 붙는 수신거부 안내. */
    val adOptOut: String = "",
    /** 전화 채널이 받는 번호 종류 — 채널 값 → `"*"` → 기본 `["mobile"]`. */
    val acceptKinds: Map<String, List<String>> = mapOf("*" to listOf("mobile"), ChannelKind.ALIMTALK to listOf("mobile", "mobile_legacy")),
)

/** 메시지 사건 — 상태를 쓴 트랜잭션 안에서 부른다(봉투는 id 만). 이름: `notify.message.sent`·`.delivered`·`.failed`. */
fun interface NotifyEvents {
    fun emit(name: String, messageId: Long)

    companion object {
        val NONE = NotifyEvents { _, _ -> }
    }
}

/** 대상 객체(`<앱>.<모델>`, pk). */
data class Related(val type: String, val id: String)

/** 이미 보내기 시작한 메시지는 취소·변경할 수 없다. */
class MessageNotQueued(message: String = "이미 보내기 시작했다") : Conflict(message, code = "message_not_queued")

/** `#{이름}` 을 값으로 바꾼다. 빠진 변수가 있으면 [InvalidArgs](발송 전 오류). */
fun render(text: String, values: Map<String, Any?>): String {
    val missing = VAR.findAll(text).map { it.groupValues[1] }.filter { it !in values }.toSortedSet()
    if (missing.isNotEmpty()) {
        throw InvalidArgs("템플릿 변수가 빠졌다", fields = missing.associate { "vars.$it" to listOf("required") })
    }
    return VAR.replace(text) { values.getValue(it.groupValues[1]).toString() }
}

/** 같은 (템플릿·수신자·대상)은 한 번만 — 기본 멱등 키. */
fun defaultKey(templateKey: String, to: String, related: Related?): String {
    val raw = "$templateKey|$to|${related?.let { "${it.type}:${it.id}" }.orEmpty()}"
    return if (raw.length <= 200) raw else "sha256:" + MessageDigest.getInstance("SHA-256").digest(raw.toByteArray()).joinToString("") { "%02x".format(it) }
}

/**
 * `notify.send` — 알림 한 건을 쌓는다(`spec/modules/notify.md` 「보내기」). 업무 변경과 **같은 트랜잭션에서** 부른다:
 * [Message] 와 Outbox 행이 함께 생기고, 보내는 일은 커밋 뒤 워커가 한다. 롤백되면 둘 다 없다.
 */
class NotifyService(
    private val em: EntityManager,
    private val outbox: OutboxService,
    private val settings: NotifySettings = NotifySettings(),
) {
    fun findTemplate(key: String): Template =
        em.createQuery("select t from Template t where t.key = :k", Template::class.java).setParameter("k", key).resultList.firstOrNull()
            ?: throw NotFound("알림 템플릿이 없다: $key")

    /** SMS 인지 LMS 인지(EUC-KR 90바이트). 표현 불가·2,000바이트 초과는 거부. */
    fun textChannel(body: String): String = textKind(body)

    /** 채널 정책 `acceptKinds` — 채널별 값 → `"*"` 값 → 기본 `["mobile"]`. */
    fun acceptKinds(channel: String): Set<String> = (settings.acceptKinds[channel] ?: settings.acceptKinds["*"] ?: listOf("mobile")).toSet()

    /** 전화 채널의 받는이 — 읽고 채널 정책으로 거른다. 틀리면 [InvalidPhone](쓰기 전). */
    fun phoneFor(channel: String, to: String): PhoneNumber {
        val number = parsePhone(to)
        if (number.acceptKind !in acceptKinds(channel)) throw InvalidPhone("not_mobile", "$channel 채널이 받지 않는 번호다", number.acceptKind)
        return number
    }

    /** 수신 거부 대조 — canonical + 원문. 채널과 무관하다(거부 한 행이 그 테넌트의 모든 광고 채널을 막는다). */
    fun optedOut(vararg recipients: String): Boolean {
        val keys = recipients.filter { it.isNotEmpty() }.flatMap { listOf(it, optOutKey(it)) }.toSet()
        if (keys.isEmpty()) return false
        return em.createQuery("select count(o) from OptOut o where o.recipient in :keys", Long::class.javaObjectType).setParameter("keys", keys).singleResult > 0
    }

    /** 수신 거부 쓰기 입구. 번호는 canonical(같은 번호의 다른 모양이 이미 있으면 그 행), 이메일(`@`)은 원문. 번호로 못 읽으면 [InvalidPhone]. */
    fun optOut(recipient: String): OptOut {
        val key = if ("@" in recipient) recipient.trim() else parsePhone(recipient).canonical
        em.createQuery("select o from OptOut o where o.recipient = :r", OptOut::class.java).setParameter("r", key).resultList.firstOrNull()?.let { return it }
        return OptOut(recipient = key, createdAt = KitClock.now()).also { em.persist(it) }
    }

    private fun adPolicy(to: List<String>, body: String, due: Instant, consent: Boolean): String {
        if (!consent) throw InvalidArgs("광고성 발송은 수신 동의가 필요하다", fields = mapOf("consent" to listOf("required")))
        val hour = due.atZone(SEOUL).hour
        if (hour >= 21 || hour < 8) throw InvalidArgs("광고성 발송은 21시~8시에 보낼 수 없다", fields = mapOf("due_at" to listOf("ad_night")))
        if (optedOut(*to.toTypedArray())) throw InvalidArgs("수신 거부한 받는이다", fields = mapOf("to" to listOf("opted_out")))
        if (settings.adOptOut.isEmpty()) throw InvalidArgs("수신 거부 방법(adOptOut)이 없다", fields = mapOf("body" to listOf("opt_out")))
        return "(광고)$body\n${settings.adOptOut}"
    }

    /** 알림 한 건. 같은 멱등 키가 이미 있으면 그 [Message] 를 돌려준다(중복 0). 채널 정책은 쌓기 전에 검사한다 — 거부되면 행을 쓰지 않는다. */
    fun send(
        templateKey: String,
        to: String,
        vars: Map<String, Any?> = emptyMap(),
        dueAt: Instant? = null,
        related: Related? = null,
        idempotencyKey: String? = null,
        consent: Boolean = false,
    ): Message {
        val template = findTemplate(templateKey)
        val number = if (template.channel in ChannelKind.PHONE) parsePhone(to) else null
        val recipient = number?.canonical ?: to
        val key = idempotencyKey ?: defaultKey(templateKey, recipient, related)
        val alias = if (idempotencyKey == null) key else null // 정규 별칭 — 기본 키로 만든 행만
        val subject = render(template.subject, vars)
        var body = render(template.body, vars)
        val at = KitClock.now()
        val due = dueAt ?: at
        var channel = template.channel
        if (channel == ChannelKind.ALIMTALK) {
            if (template.kakaoStatus != KakaoStatus.APPROVED) throw InvalidArgs("승인된 알림톡 템플릿이 아니다", fields = mapOf("template" to listOf("not_approved")))
        } else {
            if (template.purpose == Purpose.AD) body = adPolicy(listOf(to, recipient), body, due, consent)
            if (channel == ChannelKind.SMS || channel == ChannelKind.LMS) channel = textChannel(body)
        }
        if (number != null) phoneFor(channel, recipient)
        findExisting(key, alias)?.let { return it }
        val message = Message(
            recipient = recipient, channel = channel, template = template, vars = vars.mapValues { it.value.toString() },
            subject = subject, body = body, dueAt = due, idempotencyKey = key, defaultAlias = alias,
            relatedType = related?.type.orEmpty(), relatedId = related?.id.orEmpty(),
        )
        return queueMessage(message, at)
    }

    private fun findExisting(key: String, alias: String?): Message? =
        if (alias != null) {
            em.createQuery("select m from Message m where m.idempotencyKey = :k or m.defaultAlias = :k", Message::class.java).setParameter("k", key).resultList.firstOrNull()
        } else {
            em.createQuery("select m from Message m where m.idempotencyKey = :k", Message::class.java).setParameter("k", key).resultList.firstOrNull()
        }

    /**
     * [Message] 와 Outbox 행을 같은 트랜잭션에 쓴다. 전화 채널은 받는이를 읽어 canonical 로 바꾸고 채널 정책을 다시 대조한다
     * (대체 발송 포함). 거부면 [InvalidPhone] 이고 아무것도 쓰지 않는다.
     */
    fun queueMessage(message: Message, at: Instant): Message {
        if (message.channel in ChannelKind.PHONE) message.recipient = phoneFor(message.channel, message.recipient).canonical
        message.createdAt = at
        if (message.dueAt == Instant.EPOCH) message.dueAt = at
        em.persist(message)
        outbox.enqueue(SEND_TOPIC, mapOf("message_id" to checkNotNull(message.id)), "message:${message.id}", message.dueAt)
        return message
    }

    /** `queued` 이고 워커가 아직 집지 않은 Outbox 행(잠금). 아니면 [MessageNotQueued]. */
    private fun queuedRow(message: Message): Outbox {
        val row = outbox.lock(SEND_TOPIC, "message:${message.id}")
        val status = em.createQuery("select m.status from Message m where m.id = :id", String::class.java).setParameter("id", message.id).singleResult
        if (row == null || row.status != kr.co.sandcorp.kit.core.outbox.OutboxStatus.PENDING || status != MessageStatus.QUEUED) throw MessageNotQueued()
        return row
    }

    /** 예약 취소 — 메시지가 `queued` 이고 Outbox 행이 아직 `pending` 일 때만. 아니면 [MessageNotQueued]. */
    fun cancel(message: Message): Message {
        val row = queuedRow(message)
        outbox.cancel(row)
        message.status = MessageStatus.CANCELLED
        if (em.contains(message)) em.flush() else em.merge(message)
        return message
    }

    /** 예약 변경 — [cancel] 과 같은 조건. */
    fun reschedule(message: Message, dueAt: Instant): Message {
        val row = queuedRow(message)
        row.dueAt = dueAt
        message.dueAt = dueAt
        if (!em.contains(message)) em.merge(message)
        return message
    }
}

/** 수신 거부 열쇠 — 번호는 canonical, 이메일·못 읽는 값은 원문. */
fun optOutKey(recipient: String): String = if ("@" in recipient) recipient.trim() else runCatching { parsePhone(recipient).canonical }.getOrDefault(recipient)
