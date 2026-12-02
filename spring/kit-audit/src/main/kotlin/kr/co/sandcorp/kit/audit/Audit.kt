package kr.co.sandcorp.kit.audit

import jakarta.persistence.Column
import jakarta.persistence.Entity
import jakarta.persistence.Id
import jakarta.persistence.Table
import kr.co.sandcorp.kit.core.clock.KitClock
import kr.co.sandcorp.kit.core.errors.InsufficientScope
import kr.co.sandcorp.kit.core.errors.KitException
import kr.co.sandcorp.kit.core.errors.TenantError
import kr.co.sandcorp.kit.core.ids.Ulid
import kr.co.sandcorp.kit.core.tenancy.Principal
import kr.co.sandcorp.kit.core.tenancy.TenantRuntime
import org.springframework.boot.context.properties.ConfigurationProperties
import org.springframework.jdbc.datasource.DataSourceUtils
import tools.jackson.databind.json.JsonMapper
import java.sql.Connection
import java.sql.SQLException
import java.time.Instant
import java.time.OffsetDateTime
import java.time.ZoneOffset
import java.time.temporal.ChronoUnit
import java.util.Collections
import java.util.WeakHashMap
import javax.sql.DataSource

object AuditKind {
    const val CHANGE = "change"
    const val SECURITY = "security"
}

object AuditResult {
    const val OK = "ok"
    const val DENIED = "denied"
    const val ERROR = "error"
}

/** `sandcorp.kit.audit.*` — `hash-chain`(기본 꺼짐)·`ip-storage`(`raw`·`truncate`·`omit`, 모르는 값은 `omit` 처럼 닫힌다). */
@ConfigurationProperties("sandcorp.kit.audit")
class AuditProperties {
    var hashChain: Boolean = false
    var ipStorage: String = "raw"
}

/** 감사 행 — 추가만 한다(수정·삭제 API 없음). 읽기 전용 모양이고 쓰기는 [AuditRecorder] 가 JDBC 로 한다. */
@Entity
@Table(name = "kit_audit_event")
class AuditEvent(
    @Id @Column(length = 26) var id: String = "",
    @Column(length = 16, nullable = false) var kind: String = AuditKind.CHANGE,
    @Column(name = "tenant_id", length = 26) var tenantId: String? = null,
    @Column(name = "at", nullable = false) var at: Instant = Instant.EPOCH,
    @Column(name = "actor_sub", length = 255, nullable = false) var actorSub: String = "",
    @Column(name = "actor_kind", length = 16, nullable = false) var actorKind: String = "",
    @Column(name = "actor_display", length = 255, nullable = false) var actorDisplay: String = "",
    @Column(length = 16, nullable = false) var via: String = "",
    @Column(length = 100, nullable = false) var action: String = "",
    @Column(name = "target_type", length = 100, nullable = false) var targetType: String = "",
    @Column(name = "target_id", length = 64, nullable = false) var targetId: String = "",
    @Column(name = "changes", nullable = false, columnDefinition = "text") var changes: String = "{}",
    @Column(name = "meta", nullable = false, columnDefinition = "text") var meta: String = "{}",
    @Column(name = "request_id", length = 64, nullable = false) var requestId: String = "",
    @Column(length = 45, nullable = false) var ip: String = "",
    @Column(length = 16, nullable = false) var result: String = AuditResult.OK,
    @Column(length = 48, nullable = false) var chain: String = "",
    @Column(name = "chain_seq") var chainSeq: Long? = null,
    @Column(name = "prev_hash", length = 64, nullable = false) var prevHash: String = "",
    @Column(name = "row_hash", length = 64, nullable = false) var rowHash: String = "",
)

/** 사슬마다 마지막 행. 잠가서 사슬에 붙이는 쓰기를 한 줄로 세운다. */
@Entity
@Table(name = "kit_audit_chain_head")
class AuditChainHead(
    @Id @Column(length = 48) var chain: String = "",
    @Column(name = "last_seq", nullable = false) var lastSeq: Long = 0,
    @Column(name = "last_hash", length = 64, nullable = false) var lastHash: String = "",
)

/** 쓰기 직전의 감사 행(문자열은 NUL 을 바꾼 뒤의 값). */
class AuditRow(
    val id: String,
    val kind: String,
    val tenantId: String?,
    val at: Instant,
    val actor: Actor,
    val action: String,
    val targetType: String,
    val targetId: String,
    val changes: Map<String, Any?>,
    val meta: Map<String, Any?>,
    val requestId: String,
    val ip: String,
    val result: String,
    var chain: String = "",
    var chainSeq: Long? = null,
    var prevHash: String = "",
    var rowHash: String = "",
)

/** 행위자 — 문맥이 없으면 `system`, 요청인데 로그인이 없으면 `anonymous`. */
data class Actor(val sub: String, val kind: String, val display: String, val via: String) {
    companion object {
        val SYSTEM = Actor("", "system", "", "job")
    }
}

/** 감사 문맥 — 누가(주체)·어느 요청(`requestId`)·어디서(`ip`)를 기록에 붙인다. */
class AuditContext(
    val requestId: String,
    val ip: String = "",
    /** 요청 주체는 테넌트 필터가 안쪽에서 정하므로 쓸 때 읽는다. */
    val principalOf: () -> Principal? = { null },
    val anonymousVia: String = "",
    val meta: Map<String, Any?> = emptyMap(),
) {
    /** 이 문맥에서 이미 남긴 보안 기록 `(action, reason)` — 같은 거부는 1건. */
    val securitySeen: MutableSet<Pair<String, String>> = mutableSetOf()
}

object AuditContexts {
    private val current = ThreadLocal<AuditContext?>()

    fun current(): AuditContext? = current.get()

    fun <T> with(context: AuditContext, block: () -> T): T {
        val before = current.get()
        current.set(context)
        try {
            return block()
        } finally {
            if (before == null) current.remove() else current.set(before)
        }
    }

    /** 요청 밖(작업·MCP·가져오기·시험)에서 주체를 정한다. `requestId` 가 비면 새 ULID. */
    fun <T> with(principal: Principal?, requestId: String = "", ip: String = "", meta: Map<String, Any?> = emptyMap(), block: () -> T): T =
        with(AuditContext(requestId.ifEmpty { Ulid.next() }, ip, { principal }, meta = meta), block)

    fun actor(): Actor {
        val context = current.get() ?: return Actor.SYSTEM
        val principal = context.principalOf() ?: return Actor("", "anonymous", "", context.anonymousVia.ifEmpty { "job" })
        return Actor(principal.sub, principal.kind.wire, principal.display, principal.via.wire)
    }
}

/**
 * 감사 쓰기(spec/modules/audit.md 「두 저장 경로」). 감사 행을 쓰는 **유일한** 자리다 — NUL 치환·해시 사슬이 여기를 지난다.
 *
 * ① 업무 변경([recordChange]) — 업무와 **같은 트랜잭션**(스프링이 묶은 연결). 롤백되면 같이 없다.
 * ② 보안 기록([recordSecurity]·[deny]·[refuse]) — 쓰기마다 새로 여는 **별도 연결**(autocommit). 업무가 롤백돼도 남는다.
 */
class AuditRecorder(private val dataSource: DataSource, private val props: AuditProperties) {
    private val refused: MutableSet<Throwable> = Collections.newSetFromMap(WeakHashMap())

    // --- 업무 변경 ---

    /** `changes` 는 `{필드: (이전, 이후)}`. 테넌트는 문맥의 것(없으면 `null`). [result] 는 실패한 시도(MCP 도구 오류 등)를 `error` 로 남길 때. */
    fun recordChange(
        action: String,
        targetType: String,
        targetId: Any?,
        changes: Map<String, Pair<Any?, Any?>> = emptyMap(),
        meta: Map<String, Any?> = emptyMap(),
        tenantId: String? = TenantRuntime.currentOrNull()?.id,
        result: String = AuditResult.OK,
    ): AuditRow {
        val row = build(AuditKind.CHANGE, result, action, targetType, targetId, changes.mapValues { (_, v) -> listOf(AuditJson.jsonable(v.first), AuditJson.jsonable(v.second)) }, meta, tenantId)
        val connection = DataSourceUtils.getConnection(dataSource)
        try {
            write(connection, row)
        } finally {
            DataSourceUtils.releaseConnection(connection, dataSource)
        }
        return row
    }

    // --- 보안 기록 ---

    /** 같은 문맥에서 이미 남긴 `(action, reason)` 이면 `null`. */
    fun recordSecurity(
        action: String,
        reason: String,
        targetType: String = "",
        targetId: Any? = "",
        meta: Map<String, Any?> = emptyMap(),
        tenantId: String? = TenantRuntime.currentOrNull()?.id,
    ): AuditRow? {
        val context = AuditContexts.current()
        if (context != null && !context.securitySeen.add(action to reason)) return null
        val row = build(AuditKind.SECURITY, AuditResult.DENIED, action, targetType, targetId, emptyMap(), meta + ("reason" to reason), tenantId)
        dataSource.connection.use { connection ->
            connection.autoCommit = true
            write(connection, row)
        }
        return row
    }

    /** 거부를 보안 기록에 남기고 [error] 를 돌려준다(응답 때 다시 남기지 않게 표시한다). */
    fun <E : KitException> refuse(error: E, action: String, reason: String, targetType: String = "", targetId: Any? = "", meta: Map<String, Any?> = emptyMap()): E {
        recordSecurity(action, reason, targetType, targetId, meta)
        refused += error
        return error
    }

    /** 스코프 거부를 보안 기록에 남기고 던질 오류를 돌려준다: `throw recorder.deny("booking.confirm")`. */
    fun deny(scope: String, targetType: String = "", targetId: Any? = "", message: String = "", reason: String = "scope"): InsufficientScope =
        refuse(InsufficientScope(message.ifEmpty { "$scope 스코프가 없다" }), scope, reason, targetType, targetId)

    /** `security` 오류로 끝난 요청을 보안 기록에 남긴다(서비스가 이미 [refuse] 한 오류는 건너뛴다). */
    fun onErrorAnswered(error: KitException, path: String = "", method: String = "") {
        if (!error.security || error in refused) return
        val action = if (error is TenantError) "tenant.resolve" else "request.denied"
        recordSecurity(action, error.code, meta = buildMap { if (path.isNotEmpty()) put("path", path); if (method.isNotEmpty()) put("method", method) })
    }

    /** 워커 일거리가 `NotPermitted` 로 끝났다. */
    fun onWorkerDenied(error: KitException, source: String) {
        recordSecurity("worker.denied", error.code, meta = mapOf("source" to source))
    }

    // --- 쓰기 ---

    @Suppress("UNCHECKED_CAST")
    private fun build(kind: String, result: String, action: String, targetType: String, targetId: Any?, changes: Map<String, Any?>, meta: Map<String, Any?>, tenantId: String?): AuditRow {
        val context = AuditContexts.current()
        val actor = AuditContexts.actor()
        val merged = AuditJson.jsonable((context?.meta.orEmpty()) + meta) as Map<String, Any?>
        return AuditRow(
            id = Ulid.next(), kind = kind, tenantId = tenantId, at = KitClock.now().truncatedTo(ChronoUnit.MICROS), actor = actor, action = action,
            targetType = targetType, targetId = targetId?.toString().orEmpty(), changes = AuditJson.jsonable(changes) as Map<String, Any?>, meta = merged,
            requestId = context?.requestId.orEmpty(), ip = storeIp(context?.ip.orEmpty()), result = result,
        )
    }

    private fun storeIp(ip: String): String = when (props.ipStorage) {
        "raw" -> ip
        "truncate" -> truncate(ip)
        else -> ""
    }

    private fun truncate(ip: String): String {
        if (ip.isEmpty()) return ""
        val parts = ip.split(".")
        return if (parts.size == 4 && parts.all { it.toIntOrNull() in 0..255 }) "${parts[0]}.${parts[1]}.${parts[2]}.0" else ""
    }

    private fun clean(row: AuditRow): AuditRow {
        fun text(s: String) = s.replace("\u0000", AuditJson.NUL_MARK)
        @Suppress("UNCHECKED_CAST")
        return AuditRow(
            row.id, row.kind, row.tenantId, row.at, Actor(text(row.actor.sub), text(row.actor.kind), text(row.actor.display), text(row.actor.via)), text(row.action),
            text(row.targetType), text(row.targetId), AuditJson.withoutNul(row.changes) as Map<String, Any?>, AuditJson.withoutNul(row.meta) as Map<String, Any?>,
            text(row.requestId), text(row.ip), row.result,
        )
    }

    private fun write(connection: Connection, input: AuditRow) {
        val row = clean(input)
        if (props.hashChain) append(connection, row) else insert(connection, row)
        input.chain = row.chain; input.chainSeq = row.chainSeq; input.prevHash = row.prevHash; input.rowHash = row.rowHash
    }

    private fun append(connection: Connection, row: AuditRow) {
        row.chain = chainName(row.kind, row.tenantId)
        ensureHead(connection, row.chain)
        connection.prepareStatement("select last_seq, last_hash from kit_audit_chain_head where chain = ? for update").use { st ->
            st.setString(1, row.chain)
            st.executeQuery().use { rs ->
                check(rs.next()) { "사슬 머리가 없다: ${row.chain}" }
                row.chainSeq = rs.getLong(1) + 1
                row.prevHash = rs.getString(2)
            }
        }
        row.rowHash = AuditJson.rowHash(hashInput(row))
        insert(connection, row)
        connection.prepareStatement("update kit_audit_chain_head set last_seq = ?, last_hash = ? where chain = ?").use { st ->
            st.setLong(1, row.chainSeq!!); st.setString(2, row.rowHash); st.setString(3, row.chain)
            st.executeUpdate()
        }
    }

    /** 머리가 없으면 잠그지 않고 먼저 넣은 뒤 잠근다(다른 쓰기가 먼저 만들었으면 건너뛴다). */
    private fun ensureHead(connection: Connection, chain: String) {
        val exists = connection.prepareStatement("select 1 from kit_audit_chain_head where chain = ?").use { st ->
            st.setString(1, chain)
            st.executeQuery().use { it.next() }
        }
        if (exists) return
        val savepoint = if (connection.autoCommit) null else connection.setSavepoint()
        try {
            connection.prepareStatement("insert into kit_audit_chain_head (chain, last_seq, last_hash) values (?, 0, ?)").use { st ->
                st.setString(1, chain); st.setString(2, AuditJson.GENESIS)
                st.executeUpdate()
            }
        } catch (e: SQLException) {
            savepoint?.let { connection.rollback(it) } // 다른 쓰기가 먼저 만들었다
        }
    }

    private fun insert(connection: Connection, row: AuditRow) {
        connection.prepareStatement(
            "insert into kit_audit_event (id, kind, tenant_id, at, actor_sub, actor_kind, actor_display, via, action, target_type, target_id, changes, meta, " +
                "request_id, ip, result, chain, chain_seq, prev_hash, row_hash) values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        ).use { st ->
            st.setString(1, row.id); st.setString(2, row.kind); st.setString(3, row.tenantId)
            st.setObject(4, OffsetDateTime.ofInstant(row.at, ZoneOffset.UTC))
            st.setString(5, row.actor.sub); st.setString(6, row.actor.kind); st.setString(7, row.actor.display); st.setString(8, row.actor.via)
            st.setString(9, row.action); st.setString(10, row.targetType); st.setString(11, row.targetId)
            st.setString(12, MAPPER.writeValueAsString(row.changes)); st.setString(13, MAPPER.writeValueAsString(row.meta))
            st.setString(14, row.requestId); st.setString(15, row.ip); st.setString(16, row.result)
            st.setString(17, row.chain)
            if (row.chainSeq == null) st.setNull(18, java.sql.Types.BIGINT) else st.setLong(18, row.chainSeq!!)
            st.setString(19, row.prevHash); st.setString(20, row.rowHash)
            st.executeUpdate()
        }
    }

    companion object {
        val MAPPER: JsonMapper = JsonMapper.builder().build()

        fun chainName(kind: String, tenantId: String?) = "$kind:${tenantId ?: "-"}"

        fun hashInput(row: AuditRow): Map<String, Any?> = linkedMapOf(
            "id" to row.id, "chain" to row.chain, "chain_seq" to row.chainSeq, "kind" to row.kind, "tenant" to row.tenantId, "at" to AuditJson.formatAt(row.at),
            "actor_sub" to row.actor.sub, "actor_kind" to row.actor.kind, "actor_display" to row.actor.display, "via" to row.actor.via, "action" to row.action,
            "target_type" to row.targetType, "target_id" to row.targetId, "changes" to row.changes, "meta" to row.meta, "request_id" to row.requestId, "ip" to row.ip,
            "result" to row.result, "prev_hash" to row.prevHash,
        )
    }
}
