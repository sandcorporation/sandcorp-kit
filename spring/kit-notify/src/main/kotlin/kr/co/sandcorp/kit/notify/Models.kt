package kr.co.sandcorp.kit.notify

import jakarta.persistence.AttributeConverter
import jakarta.persistence.Column
import jakarta.persistence.Convert
import jakarta.persistence.Converter
import jakarta.persistence.Entity
import jakarta.persistence.FetchType
import jakarta.persistence.GeneratedValue
import jakarta.persistence.GenerationType
import jakarta.persistence.Id
import jakarta.persistence.JoinColumn
import jakarta.persistence.ManyToOne
import jakarta.persistence.Table
import jakarta.persistence.UniqueConstraint
import kr.co.sandcorp.kit.core.tenancy.TenantScoped
import tools.jackson.databind.json.JsonMapper
import java.time.Instant

object ChannelKind {
    const val EMAIL = "email"
    const val SMS = "sms"
    const val LMS = "lms"
    const val ALIMTALK = "alimtalk"

    /** 받는이가 전화번호인 채널. */
    val PHONE = setOf(SMS, LMS, ALIMTALK)
    val ALL = listOf(EMAIL, SMS, LMS, ALIMTALK)
}

object MessageStatus {
    const val QUEUED = "queued"
    const val SENDING = "sending"
    const val ACCEPTED = "accepted"
    const val DELIVERED = "delivered"
    const val FAILED = "failed"
    const val CANCELLED = "cancelled"
    const val UNKNOWN = "unknown"

    /** 접수 이후 — 더 보내지 않는다. */
    val FINAL = setOf(ACCEPTED, DELIVERED)

    /** 계정을 옮길 때 옛 계정이 아직 필요한 상태. */
    val PENDING = setOf(QUEUED, SENDING, ACCEPTED, UNKNOWN)
}

object Purpose {
    const val INFO = "info"
    const val AD = "ad"
}

object KakaoStatus {
    const val PENDING = "pending"
    const val APPROVED = "approved"
    const val REJECTED = "rejected"
}

private val MAPPER: JsonMapper = JsonMapper.builder().build()

/** 변수(`vars`) — 문자열 값만. */
@Converter
class StringMapConverter : AttributeConverter<Map<String, String>, String> {
    override fun convertToDatabaseColumn(attribute: Map<String, String>?): String = MAPPER.writeValueAsString(attribute ?: emptyMap<String, String>())

    @Suppress("UNCHECKED_CAST")
    override fun convertToEntityAttribute(dbData: String?): Map<String, String> =
        if (dbData.isNullOrEmpty()) emptyMap() else MAPPER.readValue(dbData, Map::class.java) as Map<String, String>
}

/** 알림톡 버튼(JSON 목록). */
@Converter
class JsonListConverter : AttributeConverter<List<Any?>, String> {
    override fun convertToDatabaseColumn(attribute: List<Any?>?): String = MAPPER.writeValueAsString(attribute ?: emptyList<Any?>())

    @Suppress("UNCHECKED_CAST")
    override fun convertToEntityAttribute(dbData: String?): List<Any?> =
        if (dbData.isNullOrEmpty()) emptyList() else MAPPER.readValue(dbData, List::class.java) as List<Any?>
}

/** 알림 템플릿 — 변수는 `#{이름}`. */
@Entity
@Table(name = "kit_notify_template", uniqueConstraints = [UniqueConstraint(name = "kit_notify_template_key_tenant", columnNames = ["key", "tenant_id"])])
class Template(
    @Id @GeneratedValue(strategy = GenerationType.IDENTITY) var id: Long? = null,
    @Column(name = "`key`", length = 100, nullable = false) var key: String = "",
    @Column(length = 16, nullable = false) var channel: String = ChannelKind.EMAIL,
    @Column(length = 200, nullable = false) var subject: String = "",
    @Column(nullable = false, columnDefinition = "text") var body: String = "",
    @Column(length = 8, nullable = false) var purpose: String = Purpose.INFO,
    @Column(name = "kakao_template_code", length = 100, nullable = false) var kakaoTemplateCode: String = "",
    @Column(name = "kakao_status", length = 16, nullable = false) var kakaoStatus: String = KakaoStatus.PENDING,
    @Column(nullable = false, columnDefinition = "text") @Convert(converter = JsonListConverter::class) var buttons: List<Any?> = emptyList(),
    @Column(name = "fallback_template", nullable = false, columnDefinition = "text") var fallbackTemplate: String = "",
) : TenantScoped()

/** 알림 한 건. 보내는 일은 Outbox topic `notify.send` 가 한다. */
@Entity
@Table(
    name = "kit_notify_message",
    uniqueConstraints = [
        UniqueConstraint(name = "kit_notify_message_idempotency_key_tenant", columnNames = ["idempotency_key", "tenant_id"]),
        UniqueConstraint(name = "kit_notify_message_default_alias_tenant", columnNames = ["default_alias", "tenant_id"]),
        UniqueConstraint(name = "kit_notify_message_fallback_of", columnNames = ["fallback_of_id"]),
    ],
)
class Message(
    @Id @GeneratedValue(strategy = GenerationType.IDENTITY) var id: Long? = null,
    @Column(length = 254, nullable = false) var recipient: String = "",
    @Column(length = 16, nullable = false) var channel: String = ChannelKind.EMAIL,
    @ManyToOne(fetch = FetchType.EAGER, optional = false) @JoinColumn(name = "template_id", nullable = false) var template: Template? = null,
    @Column(nullable = false, columnDefinition = "text") @Convert(converter = StringMapConverter::class) var vars: Map<String, String> = emptyMap(),
    @Column(length = 200, nullable = false) var subject: String = "",
    @Column(nullable = false, columnDefinition = "text") var body: String = "",
    @Column(name = "due_at", nullable = false) var dueAt: Instant = Instant.EPOCH,
    @Column(length = 16, nullable = false) var status: String = MessageStatus.QUEUED,
    @Column(nullable = false) var attempts: Int = 0,
    @Column(name = "provider_id", length = 200, nullable = false) var providerId: String = "",
    @Column(name = "idempotency_key", length = 200, nullable = false) var idempotencyKey: String = "",
    @Column(name = "default_alias", length = 200) var defaultAlias: String? = null,
    @Column(nullable = false, columnDefinition = "text") var error: String = "",
    @Column(name = "related_type", length = 100, nullable = false) var relatedType: String = "",
    @Column(name = "related_id", length = 64, nullable = false) var relatedId: String = "",
    @Column(name = "created_at", nullable = false) var createdAt: Instant = Instant.EPOCH,
    @Column(name = "accepted_at") var acceptedAt: Instant? = null,
    @Column(name = "delivered_at") var deliveredAt: Instant? = null,
    @ManyToOne(fetch = FetchType.LAZY) @JoinColumn(name = "fallback_of_id") var fallbackOf: Message? = null,
    @Column(length = 64, nullable = false) var adapter: String = "",
    @Column(name = "account_id", length = 200, nullable = false) var accountId: String = "",
) : TenantScoped()

/** 광고 수신거부 — 한 행이 그 테넌트의 모든 광고 채널 거부. 번호는 `canonical`, 메일은 원문. */
@Entity
@Table(name = "kit_notify_optout", uniqueConstraints = [UniqueConstraint(name = "kit_notify_optout_recipient_tenant", columnNames = ["recipient", "tenant_id"])])
class OptOut(
    @Id @GeneratedValue(strategy = GenerationType.IDENTITY) var id: Long? = null,
    @Column(length = 254, nullable = false) var recipient: String = "",
    @Column(name = "created_at", nullable = false) var createdAt: Instant = Instant.EPOCH,
) : TenantScoped()

/** 결과 웹훅 엔드포인트 — `id`(ULID)가 URL 에 들어간다. */
@Entity
@Table(name = "kit_notify_webhookendpoint")
class WebhookEndpoint(
    @Id @Column(length = 26) var id: String = "",
    @Column(length = 32, nullable = false) var provider: String = "",
    @Column(length = 64, nullable = false) var adapter: String = "",
    @Column(name = "account_id", length = 200, nullable = false) var accountId: String = "",
    @Convert(converter = WebhookSecretConverter::class)
    @Column(nullable = false, columnDefinition = "text") var secret: String = "",
) : TenantScoped()

/** 웹훅 서명 비밀의 열 변환 — 열에는 봉인한 값, 엔티티에는 평문. 봉인 전의 옛 평문 행은 그대로 읽히고 다음 저장이 봉인한다. */
@Converter
class WebhookSecretConverter : AttributeConverter<String, String> {
    override fun convertToDatabaseColumn(attribute: String?): String? = attribute?.let { sealSecret(it) }

    override fun convertToEntityAttribute(dbData: String?): String? = dbData?.let { unsealSecret(it) }
}

internal fun sealSecret(plain: String): String {
    val seal = NotifyRuntime.seal ?: throw kr.co.sandcorp.kit.core.errors.KitConfigError("웹훅 서명 비밀을 봉인할 키(sandcorp.kit.auth.key-encryption-key)가 없다")
    return seal.encrypt(plain.toByteArray())
}

internal fun unsealSecret(stored: String): String {
    val seal = NotifyRuntime.seal ?: throw kr.co.sandcorp.kit.core.errors.KitConfigError("웹훅 서명 비밀을 풀 키(sandcorp.kit.auth.key-encryption-key)가 없다")
    return if (seal.isSealed(stored)) String(seal.decrypt(stored)) else stored
}
