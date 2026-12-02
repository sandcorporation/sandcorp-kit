package kr.co.sandcorp.kit.core.outbox

import jakarta.persistence.AttributeConverter
import jakarta.persistence.Column
import jakarta.persistence.Convert
import jakarta.persistence.Converter
import jakarta.persistence.Entity
import jakarta.persistence.Id
import jakarta.persistence.Index
import jakarta.persistence.Table
import jakarta.persistence.UniqueConstraint
import kr.co.sandcorp.kit.core.errors.KitConfigError
import kr.co.sandcorp.kit.core.ext.RegistryConflict
import kr.co.sandcorp.kit.core.ops.JsonMapConverter
import kr.co.sandcorp.kit.core.transitions.Condition
import kr.co.sandcorp.kit.core.transitions.Edge
import kr.co.sandcorp.kit.core.transitions.Kind
import kr.co.sandcorp.kit.core.transitions.StateMachine
import kr.co.sandcorp.kit.core.transitions.wire
import java.time.Duration
import java.time.Instant

/** 임대 길이 — 집을 때 `now + 5분`(`spec/modules/core.md` 「Outbox·워커」). */
val LEASE: Duration = Duration.ofMinutes(5)

/** n 번째 실패 뒤 다음 시도까지의 간격(분). 벡터 `core/outbox-retry.json`. */
val RETRY_MINUTES: List<Long> = listOf(1, 5, 15, 60, 180, 360, 720)

/** 기본 총 시도 수. */
const val DEFAULT_MAX_ATTEMPTS = 8

/** [failures] 번째 실패 뒤 기다릴 시간. 간격표를 넘으면 `null`. */
fun retryDelay(failures: Int): Duration? = RETRY_MINUTES.getOrNull(failures - 1)?.let(Duration::ofMinutes)

enum class OutboxStatus { PENDING, SENDING, DONE, DEAD, UNKNOWN }

/** DB 값은 소문자(Django 판과 같은 표). */
@Converter
class OutboxStatusConverter : AttributeConverter<OutboxStatus, String> {
    override fun convertToDatabaseColumn(attribute: OutboxStatus?): String? = attribute?.wire()

    override fun convertToEntityAttribute(dbData: String?): OutboxStatus? = dbData?.let { OutboxStatus.valueOf(it.uppercase()) }
}

/**
 * 커밋 뒤에 할 외부 효과 한 건. 전달 보장은 최소 한 번. 테넌트가 없으면(전역 작업) [tenantId] 가 `null` — 워커가 행의 테넌트로 문맥을 연다.
 * 테넌트 필터가 걸리는 모델이 아니다(워커가 문맥 없이 여러 테넌트 행을 잡는다).
 */
@Entity
@Table(
    name = "kit_core_outbox",
    uniqueConstraints = [UniqueConstraint(name = "kit_core_outbox_key", columnNames = ["idempotency_key", "topic"])],
    indexes = [Index(name = "kit_core_outbox_due", columnList = "due_at, status")],
)
class Outbox(
    @Id @Column(length = 26) var id: String = "",
    @Column(name = "tenant_id", length = 26) var tenantId: String? = null,
    @Column(length = 100, nullable = false) var topic: String = "",
    @Column(nullable = false, columnDefinition = "text") @Convert(converter = JsonMapConverter::class) var payload: Map<String, Any?> = emptyMap(),
    @Column(name = "idempotency_key", length = 200, nullable = false) var idempotencyKey: String = "",
    @Column(name = "due_at", nullable = false) var dueAt: Instant = Instant.EPOCH,
    @Column(nullable = false) var attempts: Int = 0,
    @Column(name = "max_attempts", nullable = false) var maxAttempts: Int = DEFAULT_MAX_ATTEMPTS,
    @Column(name = "locked_until") var lockedUntil: Instant? = null,
    @Column(name = "lookup_first", nullable = false) var lookupFirst: Boolean = false,
    @Column(length = 16, nullable = false) @Convert(converter = OutboxStatusConverter::class) var status: OutboxStatus = OutboxStatus.PENDING,
    @Column(name = "last_error", nullable = false, columnDefinition = "text") var lastError: String = "",
    @Column(name = "created_at", nullable = false) var createdAt: Instant = Instant.EPOCH,
    @Column(name = "finished_at") var finishedAt: Instant? = null,
)

/** 워커 박동 — `worker_id` 마다 한 행(30초마다 `at` 을 쓴다). */
@Entity
@Table(name = "kit_core_workerheartbeat")
class WorkerHeartbeat(
    @Id @Column(name = "worker_id", length = 100) var workerId: String = "",
    @Column(nullable = false) var at: Instant = Instant.EPOCH,
)

/** 전이표 `outbox.OUTBOX`(벡터 `core/outbox/transitions.json`). */
val OUTBOX: StateMachine<OutboxStatus> by lazy {
    StateMachine(
        entity = Outbox::class.java,
        label = "kit_core.Outbox",
        states = OutboxStatus::class.java,
        kinds = mapOf(
            OutboxStatus.PENDING to Kind.OPEN,
            OutboxStatus.SENDING to Kind.LEASED,
            OutboxStatus.DONE to Kind.DONE,
            OutboxStatus.DEAD to Kind.FAILED,
            OutboxStatus.UNKNOWN to Kind.NEEDS_HUMAN,
        ),
        initial = setOf(OutboxStatus.PENDING),
        edges = mapOf(
            "pick" to Edge(
                setOf(OutboxStatus.PENDING, OutboxStatus.SENDING),
                OutboxStatus.SENDING,
                where = Condition(
                    "(e.status = :kit_pending AND e.dueAt <= :now) OR (e.status = :kit_sending AND e.lockedUntil < :now)",
                    mapOf("kit_pending" to OutboxStatus.PENDING, "kit_sending" to OutboxStatus.SENDING),
                ),
            ),
            "finish" to Edge(setOf(OutboxStatus.SENDING), OutboxStatus.DONE),
            "retry" to Edge(setOf(OutboxStatus.SENDING), OutboxStatus.PENDING),
            "give_up" to Edge(setOf(OutboxStatus.SENDING), OutboxStatus.DEAD),
            "uncertain" to Edge(setOf(OutboxStatus.SENDING), OutboxStatus.UNKNOWN),
            "cancel" to Edge(setOf(OutboxStatus.PENDING), OutboxStatus.DONE),
            "requeue" to Edge(setOf(OutboxStatus.DEAD, OutboxStatus.UNKNOWN), OutboxStatus.PENDING, manual = true),
        ),
        register = false, // 봉인 뒤 처음 쓰여도 되도록 전역 등록부에 올리지 않는다
    )
}

/** 재조회 결과 — 보냈는지. */
enum class Seen {
    /** 이미 닿았다 — 다시 보내지 않고 `done`. */
    DONE,

    /** 닿지 않았다 — 다시 보낸다. */
    NOT_FOUND,

    /** 재조회할 수 없다 — 사람 확인(`unknown`). */
    UNKNOWN,
}

/**
 * topic 하나의 처리기. [send] 가 오류를 갈래(`Transient`·`Rejected`·`NeedsHuman` …)로 올리면 워커가 행 결과를 정한다.
 * [lookup] 은 임대가 끝나 다시 집은 행이 보내기 **전에** 앞 시도가 닿았는지 본다. [failed] 는 행이 `dead`·`unknown` 으로 끝나면
 * 업무 쪽 상태를 맞추려고 부른다(예외는 운영 로그에만).
 */
interface OutboxHandler {
    fun send(row: Outbox)

    fun lookup(row: Outbox): Seen = Seen.UNKNOWN

    fun failed(row: Outbox, error: String) {}
}

/** topic → 처리기(topic 마다 하나, 다른 클래스를 겹치면 [RegistryConflict]). */
class OutboxHandlers {
    private val handlers = linkedMapOf<String, OutboxHandler>()
    private val checks = linkedMapOf<String, (Outbox) -> Unit>()

    @Synchronized
    fun register(topic: String, handler: OutboxHandler) {
        val existing = handlers[topic]
        if (existing != null && existing.javaClass != handler.javaClass) {
            throw RegistryConflict("outbox 처리기 $topic: ${existing.javaClass.simpleName} 이(가) 이미 등록돼 있다")
        }
        if (existing == null) handlers[topic] = handler
    }

    @Synchronized
    fun forTopic(topic: String): OutboxHandler? = handlers[topic]

    @Synchronized
    fun topics(): Set<String> = handlers.keys.toSet()

    /** 재큐 적격 훅 — topic 마다 하나(다른 함수를 겹치면 [KitConfigError]). `Rejected` 를 올리면 행은 그대로다. */
    @Synchronized
    fun requeueCheck(topic: String, check: (Outbox) -> Unit) {
        val existing = checks[topic]
        if (existing != null && existing !== check) throw KitConfigError("outbox 재큐 훅 $topic: 이미 등록돼 있다")
        checks[topic] = check
    }

    @Synchronized
    fun requeueCheckFor(topic: String): ((Outbox) -> Unit)? = checks[topic]
}
