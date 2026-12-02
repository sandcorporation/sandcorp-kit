package kr.co.sandcorp.kit.ai

import jakarta.persistence.AttributeConverter
import jakarta.persistence.Column
import jakarta.persistence.Convert
import jakarta.persistence.Converter
import jakarta.persistence.Entity
import jakarta.persistence.FetchType
import jakarta.persistence.GeneratedValue
import jakarta.persistence.GenerationType
import jakarta.persistence.Id
import jakarta.persistence.Index
import jakarta.persistence.JoinColumn
import jakarta.persistence.ManyToOne
import jakarta.persistence.Table
import jakarta.persistence.UniqueConstraint
import kr.co.sandcorp.kit.core.ids.Ulid
import kr.co.sandcorp.kit.core.tenancy.TenantScoped
import kr.co.sandcorp.kit.core.transitions.Edge
import kr.co.sandcorp.kit.core.transitions.Kind
import kr.co.sandcorp.kit.core.transitions.StateMachine
import kr.co.sandcorp.kit.core.transitions.wire
import org.hibernate.annotations.Mutability
import org.hibernate.type.descriptor.java.ImmutableMutabilityPlan
import java.math.BigDecimal
import java.time.Instant

/** AI 실행 상태. DB 값은 소문자(Django 판과 같은 표). */
enum class AiStatus { PENDING, OK, ERROR, REFUSED, BUDGET_EXCEEDED }

@Converter
class AiStatusConverter : AttributeConverter<AiStatus, String> {
    override fun convertToDatabaseColumn(attribute: AiStatus?): String? = attribute?.wire()

    override fun convertToEntityAttribute(dbData: String?): AiStatus? = dbData?.let { AiStatus.valueOf(it.uppercase()) }
}

/** JSON 객체 열(글). */
@Converter
class JsonMapConverter : AttributeConverter<Map<String, Any?>, String> {
    override fun convertToDatabaseColumn(attribute: Map<String, Any?>?): String = AI_MAPPER.writeValueAsString(attribute ?: emptyMap<String, Any?>())

    @Suppress("UNCHECKED_CAST")
    override fun convertToEntityAttribute(dbData: String?): Map<String, Any?> =
        if (dbData.isNullOrEmpty()) emptyMap() else AI_MAPPER.readValue(dbData, Map::class.java) as Map<String, Any?>
}

/** JSON 객체 열(글, 널 허용). */
@Converter
class NullableJsonMapConverter : AttributeConverter<Map<String, Any?>?, String?> {
    override fun convertToDatabaseColumn(attribute: Map<String, Any?>?): String? = attribute?.let { AI_MAPPER.writeValueAsString(it) }

    @Suppress("UNCHECKED_CAST")
    override fun convertToEntityAttribute(dbData: String?): Map<String, Any?>? =
        if (dbData.isNullOrEmpty()) null else AI_MAPPER.readValue(dbData, Map::class.java) as Map<String, Any?>
}

/** JSON 목록 열(글). */
@Converter
class JsonListConverter : AttributeConverter<List<Any?>, String> {
    override fun convertToDatabaseColumn(attribute: List<Any?>?): String = AI_MAPPER.writeValueAsString(attribute ?: emptyList<Any?>())

    @Suppress("UNCHECKED_CAST")
    override fun convertToEntityAttribute(dbData: String?): List<Any?> =
        if (dbData.isNullOrEmpty()) emptyList() else AI_MAPPER.readValue(dbData, List::class.java) as List<Any?>
}

/** 프롬프트 판 — 고치지 않고 새로 더한다. 키마다 활성은 하나. 테넌트 밖(키트 전체)의 표다. */
@Entity
@Table(name = "kit_ai_promptversion", uniqueConstraints = [UniqueConstraint(name = "kit_ai_promptversion_uq1", columnNames = ["key", "version"])])
class PromptVersion(
    @Id @GeneratedValue(strategy = GenerationType.IDENTITY) var id: Long? = null,
    @Column(name = "`key`", length = 100, nullable = false) var key: String = "",
    @Column(nullable = false) var version: Int = 1,
    @Column(name = "`system`", nullable = false, columnDefinition = "text") var system: String = "",
    @Column(nullable = false, columnDefinition = "text") var template: String = "",
    @Column(nullable = false, columnDefinition = "text") @Mutability(ImmutableMutabilityPlan::class) @Convert(converter = JsonMapConverter::class) var params: Map<String, Any?> = emptyMap(),
    @Column(name = "output_schema", columnDefinition = "text") @Mutability(ImmutableMutabilityPlan::class) @Convert(converter = NullableJsonMapConverter::class) var outputSchema: Map<String, Any?>? = null,
    @Column(nullable = false) var active: Boolean = true,
    @Column(name = "created_by", length = 300, nullable = false) var createdBy: String = "",
    @Column(name = "created_at", nullable = false) var createdAt: Instant = Instant.EPOCH,
)

/** 테넌트의 달(`YYYY-MM`)별 비용. 예약은 이 행을 잠그고 더한다. */
@Entity
@Table(name = "kit_ai_aibudget", uniqueConstraints = [UniqueConstraint(name = "kit_ai_aibudget_uq1", columnNames = ["month", "tenant_id"])])
class AiBudget(
    @Id @GeneratedValue(strategy = GenerationType.IDENTITY) var id: Long? = null,
    @Column(name = "`month`", length = 7, nullable = false) var month: String = "",
    @Column(nullable = false, precision = 14, scale = 4) var spent: BigDecimal = BigDecimal.ZERO,
    @Column(nullable = false, precision = 14, scale = 4) var reserved: BigDecimal = BigDecimal.ZERO,
) : TenantScoped()

/** LLM 호출 한 번. 대체 모델로 넘어가면 새 행(`fallbackFrom`)이다. */
@Entity
@Table(name = "kit_ai_airun", indexes = [Index(name = "kit_ai_airun_ix1", columnList = "created_at, settled_at"), Index(name = "kit_ai_airun_ix2", columnList = "created_at, tenant_id")])
class AiRun(
    @Id @Column(length = 26) var id: String = Ulid.next(),
    @Column(length = 100, nullable = false) var purpose: String = "",
    @ManyToOne(fetch = FetchType.EAGER) @JoinColumn(name = "prompt_version_id") var promptVersion: PromptVersion? = null,
    @Column(length = 32, nullable = false) var provider: String = "",
    @Column(length = 100, nullable = false) var model: String = "",
    @Column(name = "input_ref", length = 200, nullable = false) var inputRef: String = "",
    @Column(name = "input_digest", length = 64, nullable = false) var inputDigest: String = "",
    @Column(name = "input_text", nullable = false, columnDefinition = "text") var inputText: String = "",
    @Column(columnDefinition = "text") @Mutability(ImmutableMutabilityPlan::class) @Convert(converter = NullableJsonMapConverter::class) var output: Map<String, Any?>? = null,
    @Column(name = "`usage`", nullable = false, columnDefinition = "text") @Mutability(ImmutableMutabilityPlan::class) @Convert(converter = JsonMapConverter::class) var usage: Map<String, Any?> = emptyMap(),
    @Column(name = "cost_krw", nullable = false, precision = 14, scale = 4) var costKrw: BigDecimal = BigDecimal.ZERO,
    @Column(name = "reserved_krw", nullable = false, precision = 14, scale = 4) var reservedKrw: BigDecimal = BigDecimal.ZERO,
    @Column(name = "`month`", length = 7, nullable = false) var month: String = "",
    @Column(name = "latency_ms", nullable = false) var latencyMs: Int = 0,
    @Column(length = 16, nullable = false) @Convert(converter = AiStatusConverter::class) var status: AiStatus = AiStatus.PENDING,
    @Column(nullable = false, columnDefinition = "text") var error: String = "",
    @Column(name = "error_code", length = 40, nullable = false) var errorCode: String = "",
    @Column(length = 300, nullable = false) var principal: String = "",
    @Column(name = "principal_kind", length = 16, nullable = false) var principalKind: String = "",
    @ManyToOne(fetch = FetchType.LAZY) @JoinColumn(name = "fallback_from_id") var fallbackFrom: AiRun? = null,
    @Column(name = "created_at", nullable = false) var createdAt: Instant = Instant.EPOCH,
    @Column(name = "settled_at") var settledAt: Instant? = null,
) : TenantScoped()

/** 전이표 `ai.budget.AI_RUNS`(벡터 `ai/transitions.json`) — 정산 조건은 서비스가 `settled_at IS NULL` 로 건다(출발 상태 조건 없음). */
val AI_RUNS: StateMachine<AiStatus> by lazy {
    StateMachine(
        entity = AiRun::class.java,
        label = "kit_ai.AiRun",
        states = AiStatus::class.java,
        kinds = mapOf(
            AiStatus.PENDING to Kind.OPEN,
            AiStatus.OK to Kind.DONE,
            AiStatus.REFUSED to Kind.FAILED,
            AiStatus.ERROR to Kind.FAILED,
            AiStatus.BUDGET_EXCEEDED to Kind.FAILED,
        ),
        initial = setOf(AiStatus.PENDING, AiStatus.BUDGET_EXCEEDED),
        edges = mapOf(
            "settle_ok" to Edge(null, AiStatus.OK),
            "settle_refused" to Edge(null, AiStatus.REFUSED),
            "settle_error" to Edge(null, AiStatus.ERROR),
        ),
        register = false,
    )
}

object ProposalStatus {
    const val PENDING = "pending"
    const val APPROVED = "approved"
    const val REJECTED = "rejected"
    const val EXPIRED = "expired"
    const val EXECUTING = "executing"
    const val EXECUTED = "executed"
    const val FAILED = "failed"
}

object Origin {
    const val MANUAL = "manual"
    const val MCP = "mcp"
    const val RULE = "rule"
}

object DecisionKind {
    const val HUMAN = "human"
    const val AUTO = "auto"
}

object RuleMode {
    const val AUTO = "auto"
    const val APPROVE = "approve"
    val ALL = setOf(AUTO, APPROVE)
}

object RunStatus {
    const val PENDING = "pending"
    const val RUNNING = "running"
    const val DONE = "done"
    const val FAILED = "failed"
    const val SKIPPED = "skipped"
}

/** 자동화 규칙(테넌트). */
@Entity
@Table(name = "kit_ai_rule", indexes = [Index(name = "kit_ai_rule_ix1", columnList = "enabled, tenant_id, trigger")])
class Rule(
    @Id @GeneratedValue(strategy = GenerationType.IDENTITY) var id: Long? = null,
    @Column(length = 200, nullable = false) var name: String = "",
    @Column(name = "`trigger`", length = 100, nullable = false) var trigger: String = "",
    @Column(name = "`condition`", nullable = false, columnDefinition = "text") @Mutability(ImmutableMutabilityPlan::class) @Convert(converter = JsonListConverter::class) var condition: List<Any?> = emptyList(),
    @Column(length = 100, nullable = false) var purpose: String = "",
    @Column(name = "prompt_key", length = 100, nullable = false) var promptKey: String = "",
    @Column(name = "action_key", length = 100, nullable = false) var actionKey: String = "",
    @Column(length = 8, nullable = false) var mode: String = RuleMode.APPROVE,
    @Column(nullable = false, columnDefinition = "text") @Mutability(ImmutableMutabilityPlan::class) @Convert(converter = JsonListConverter::class) var scopes: List<Any?> = emptyList(),
    @Column(nullable = false) var enabled: Boolean = true,
    @Column(length = 64, nullable = false) var owner: String = "",
    @Column(nullable = false) var version: Int = 1,
    @Column(name = "created_at", nullable = false) var createdAt: Instant = Instant.EPOCH,
    @Column(name = "updated_at", nullable = false) var updatedAt: Instant = Instant.EPOCH,
) : TenantScoped() {
    val scopeSet: Set<String> get() = scopes.map { it.toString() }.toSet()
}

/** 승인 큐의 제안 — 초안을 사람이 결정하고 실행한다. */
@Entity
@Table(
    name = "kit_ai_proposal",
    indexes = [Index(name = "kit_ai_proposal_ix1", columnList = "created_at, status, tenant_id"), Index(name = "kit_ai_proposal_ix2", columnList = "lease_until, status")],
)
class Proposal(
    @Id @Column(length = 26) var id: String = Ulid.next(),
    @Column(name = "action_key", length = 100, nullable = false) var actionKey: String = "",
    @Column(name = "target_type", length = 100, nullable = false) var targetType: String = "",
    @Column(name = "target_id", length = 64, nullable = false) var targetId: String = "",
    @Column(name = "target_version", length = 64, nullable = false) var targetVersion: String = "",
    @Column(nullable = false, columnDefinition = "text") @Mutability(ImmutableMutabilityPlan::class) @Convert(converter = JsonMapConverter::class) var payload: Map<String, Any?> = emptyMap(),
    @Column(name = "draft_text", nullable = false, columnDefinition = "text") var draftText: String = "",
    @Column(nullable = false, columnDefinition = "text") var reason: String = "",
    @ManyToOne(fetch = FetchType.LAZY) @JoinColumn(name = "ai_run_id") var aiRun: AiRun? = null,
    @ManyToOne(fetch = FetchType.EAGER) @JoinColumn(name = "rule_id") var rule: Rule? = null, // 트랜잭션 밖(워커·HTTP)에서 근원을 읽는다 — 지연이면 세션 없음 오류
    @Column(length = 8, nullable = false) var origin: String = Origin.MANUAL,
    @Column(name = "requested_by_user", length = 64, nullable = false) var requestedByUser: String = "",
    @Column(name = "requested_via", length = 8, nullable = false) var requestedVia: String = "",
    @Column(name = "requested_scopes", nullable = false, columnDefinition = "text") @Mutability(ImmutableMutabilityPlan::class) @Convert(converter = JsonListConverter::class) var requestedScopes: List<Any?> = emptyList(),
    @Column(name = "rule_owner_user", length = 64, nullable = false) var ruleOwnerUser: String = "",
    @Column(name = "decision_kind", length = 8, nullable = false) var decisionKind: String = "",
    @Column(name = "executor_principal", length = 100, nullable = false) var executorPrincipal: String = "",
    @Column(length = 10, nullable = false) var status: String = ProposalStatus.PENDING,
    @Column(nullable = false) var version: Int = 1,
    @Column(name = "decided_by_user", length = 64, nullable = false) var decidedByUser: String = "",
    @Column(name = "decided_at") var decidedAt: Instant? = null,
    @Column(name = "decision_note", nullable = false, columnDefinition = "text") var decisionNote: String = "",
    @Column(nullable = false) var edited: Boolean = false,
    @Column(name = "expires_at", nullable = false) var expiresAt: Instant = Instant.EPOCH,
    @Column(name = "execution_key", length = 26, nullable = false) var executionKey: String = "",
    @Column(name = "lease_until") var leaseUntil: Instant? = null,
    @Column(nullable = false) var attempts: Int = 0,
    @Column(columnDefinition = "text") @Mutability(ImmutableMutabilityPlan::class) @Convert(converter = NullableJsonMapConverter::class) var result: Map<String, Any?>? = null,
    @Column(length = 64, nullable = false) var failure: String = "",
    @Column(name = "created_at", nullable = false) var createdAt: Instant = Instant.EPOCH,
    @Column(name = "executed_at") var executedAt: Instant? = null,
) : TenantScoped() {
    val requestedScopeSet: Set<String> get() = requestedScopes.map { it.toString() }.toSet()
}

/** 규칙 걸림 한 건 — `(rule, dedupeKey)` 유일. */
@Entity
@Table(
    name = "kit_ai_rulerun",
    uniqueConstraints = [UniqueConstraint(name = "kit_ai_rulerun_uq1", columnNames = ["dedupe_key", "rule_id"])],
    indexes = [Index(name = "kit_ai_rulerun_ix1", columnList = "created_at, rule_id"), Index(name = "kit_ai_rulerun_ix2", columnList = "lease_until, status")],
)
class RuleRun(
    @Id @Column(length = 26) var id: String = Ulid.next(),
    @ManyToOne(fetch = FetchType.EAGER, optional = false) @JoinColumn(name = "rule_id", nullable = false) var rule: Rule? = null,
    @Column(length = 100, nullable = false) var event: String = "",
    @Column(name = "dedupe_key", length = 200, nullable = false) var dedupeKey: String = "",
    @Column(name = "fields", nullable = false, columnDefinition = "text") @Mutability(ImmutableMutabilityPlan::class) @Convert(converter = JsonMapConverter::class) var fields: Map<String, Any?> = emptyMap(),
    @Column(length = 8, nullable = false) var status: String = RunStatus.PENDING,
    @Column(name = "lease_until") var leaseUntil: Instant? = null,
    @Column(nullable = false) var attempts: Int = 0,
    @ManyToOne(fetch = FetchType.LAZY) @JoinColumn(name = "ai_run_id") var aiRun: AiRun? = null,
    @ManyToOne(fetch = FetchType.LAZY) @JoinColumn(name = "proposal_id") var proposal: Proposal? = null,
    @Column(length = 64, nullable = false) var failure: String = "",
    @Column(nullable = false) var depth: Int = 0,
    @Column(name = "created_at", nullable = false) var createdAt: Instant = Instant.EPOCH,
    @Column(name = "finished_at") var finishedAt: Instant? = null,
) : TenantScoped()

/** 「AI 초안」 표시 — 필드마다 한 줄. */
@Entity
@Table(name = "kit_ai_aiauthored", uniqueConstraints = [UniqueConstraint(name = "kit_ai_aiauthored_uq1", columnNames = ["field", "target_id", "target_type", "tenant_id"])])
class AiAuthored(
    @Id @GeneratedValue(strategy = GenerationType.IDENTITY) var id: Long? = null,
    @Column(name = "target_type", length = 100, nullable = false) var targetType: String = "",
    @Column(name = "target_id", length = 64, nullable = false) var targetId: String = "",
    @Column(length = 100, nullable = false) var field: String = "",
    @ManyToOne(fetch = FetchType.LAZY) @JoinColumn(name = "ai_run_id") var aiRun: AiRun? = null,
    @ManyToOne(fetch = FetchType.LAZY) @JoinColumn(name = "proposal_id") var proposal: Proposal? = null,
    @Column(nullable = false) var edited: Boolean = false,
    @Column(name = "updated_at", nullable = false) var updatedAt: Instant = Instant.EPOCH,
) : TenantScoped()
