package kr.co.sandcorp.kit.core.ops

import jakarta.persistence.AttributeConverter
import jakarta.persistence.Column
import jakarta.persistence.Convert
import jakarta.persistence.Converter
import jakarta.persistence.Entity
import jakarta.persistence.EntityManager
import jakarta.persistence.GeneratedValue
import jakarta.persistence.GenerationType
import jakarta.persistence.Id
import jakarta.persistence.LockModeType
import jakarta.persistence.Table
import jakarta.persistence.UniqueConstraint
import kr.co.sandcorp.kit.core.clock.KitClock
import kr.co.sandcorp.kit.core.errors.FieldErrors
import kr.co.sandcorp.kit.core.errors.InvalidArgs
import kr.co.sandcorp.kit.core.errors.KitConfigError
import kr.co.sandcorp.kit.core.errors.NotPermitted
import kr.co.sandcorp.kit.core.errors.Rejected
import kr.co.sandcorp.kit.core.ext.TenantContext
import org.slf4j.LoggerFactory
import org.springframework.context.ApplicationEventPublisher
import org.springframework.transaction.PlatformTransactionManager
import org.springframework.transaction.support.TransactionTemplate
import tools.jackson.databind.json.JsonMapper
import java.time.Instant

// 운영 설정(`core.ops`, spec/modules/core.md 「운영 설정」) — 재배포 없이 바꾸는 업무 정책값과 그 이력.
// 선언 [OpsSetting] → 저장 [OpsSettingsRow]·[OpsSettingChange] → 읽기 [OpsSettingsService.get] → 쓰기 [OpsSettingsService.update].
// 쓰기 주체 판정은 [OpsWriteGuard] 가 한다(기본: 관리 명령·마이그레이션 표지가 선 `system` 만 — 사람 판정은 권한 모듈이 얹는다).

private val NAME = Regex("[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)+")
private val SECRET_WORDS = setOf("secret", "password", "passwd", "pwd", "token", "key", "apikey", "privatekey", "credential")
private val log = LoggerFactory.getLogger("kr.co.sandcorp.kit.ops")
private val MAPPER: JsonMapper = JsonMapper.builder().build()
const val GLOBAL_SCOPE_KEY = "*"
const val OPS_UNIQUE_KEY = "kit_core_opssettings_scope_key"

enum class OpsScope { GLOBAL, TENANT }

/** 선언 하나. [get] 은 [OpsSettingsService] 를 거쳐 읽는다. */
class OpsSetting<T : Any>(
    val name: String,
    val kind: OpsKind<T>,
    val default: T,
    val scope: OpsScope,
    val label: String,
    val readScope: String? = null,
)

/** 선언 등록부 — 이름 유일·비밀 이름 금지·기본값 범위 검사. */
class OpsDeclarations {
    private val all = LinkedHashMap<String, OpsSetting<*>>()

    @Synchronized
    fun <T : Any> declare(name: String, kind: OpsKind<T>, default: T, scope: OpsScope, label: String, readScope: String? = null): OpsSetting<T> {
        if (!NAME.matches(name)) throw KitConfigError("운영 설정 이름은 `<모듈>.<…>` 소문자: '$name'")
        // 비밀은 선언할 수 없다 — 이름 토막(`.`·`_` 로 가른 낱말) 하나가 비밀 낱말(뒤에 s 가 붙어도)이면 설정 오류
        for (word in name.split('.', '_')) {
            if (word.removeSuffix("s") in SECRET_WORDS || word in SECRET_WORDS) throw KitConfigError("운영 설정에 비밀을 선언할 수 없다: '$name'")
        }
        if (name in all) throw KitConfigError("운영 설정 이름이 겹친다: '$name'")
        kind.checkDefault(name, default)
        return OpsSetting(name, kind, default, scope, label, readScope).also { all[name] = it }
    }

    @Synchronized
    operator fun get(name: String): OpsSetting<*>? = all[name]

    @Synchronized
    fun all(): List<OpsSetting<*>> = all.values.sortedBy { it.name }
}

@Converter
class JsonMapConverter : AttributeConverter<Map<String, Any?>, String> {
    override fun convertToDatabaseColumn(attribute: Map<String, Any?>?): String = MAPPER.writeValueAsString(attribute ?: emptyMap<String, Any?>())

    @Suppress("UNCHECKED_CAST")
    override fun convertToEntityAttribute(dbData: String?): Map<String, Any?> =
        if (dbData.isNullOrEmpty()) emptyMap() else MAPPER.readValue(dbData, Map::class.java) as Map<String, Any?>
}

/** 범위(전역 `*` 또는 테넌트 id) 하나의 값 묶음. [version] 은 값이 바뀔 때마다 오른다. */
@Entity
@Table(name = "kit_core_opssettings", uniqueConstraints = [UniqueConstraint(name = OPS_UNIQUE_KEY, columnNames = ["scope_key"])])
class OpsSettingsRow(
    @Id @GeneratedValue(strategy = GenerationType.IDENTITY) var id: Long? = null,
    @Column(name = "scope_key", length = 26, nullable = false) var scopeKey: String = "",
    @Column(name = "tenant_id", length = 26) var tenantId: String? = null,
    @Column(name = "`values`", nullable = false, columnDefinition = "text") @Convert(converter = JsonMapConverter::class) var values: Map<String, Any?> = emptyMap(),
    @Column(nullable = false) var version: Int = 0,
)

/** 바꾼 이름 하나에 행 하나. */
@Entity
@Table(name = "kit_core_opssettingchange")
class OpsSettingChange(
    @Id @GeneratedValue(strategy = GenerationType.IDENTITY) var id: Long? = null,
    @Column(name = "scope_key", length = 26, nullable = false) var scopeKey: String = "",
    @Column(name = "tenant_id", length = 26) var tenantId: String? = null,
    @Column(length = 100, nullable = false) var name: String = "",
    @Column(columnDefinition = "text") var before: String? = null,
    @Column(columnDefinition = "text") var after: String? = null,
    @Column(name = "actor_user_id", length = 64, nullable = false) var actorUserId: String = "",
    @Column(name = "actor_sub", length = 200, nullable = false) var actorSub: String = "",
    @Column(length = 16, nullable = false) var via: String = "",
    @Column(nullable = false, columnDefinition = "text") var reason: String = "",
    @Column(name = "at", nullable = false) var at: Instant = Instant.EPOCH,
)

/** 쓰기 주체. [trusted] 는 관리 명령·마이그레이션 진입점 표지(`cli`·`migration`). */
class OpsActor(val sub: String, val kind: String, val via: String, val trusted: Boolean = false) {
    companion object {
        /** 관리 명령 진입점의 `system` 주체. */
        fun cli(name: String = "kit_ops") = OpsActor("cli:$name", "system", "cli", trusted = true)

        fun migration(name: String) = OpsActor("migration:$name", "system", "migration", trusted = true)
    }
}

/** 쓰기 행렬 판정 — 통과하면 조용히, 아니면 [NotPermitted]. */
fun interface OpsWriteGuard {
    fun check(actor: OpsActor, setting: OpsSetting<*>, tenantId: String?)

    companion object {
        /** 표지가 선 `system` 만. 사람 판정(스코프·테넌트 일치)은 권한 모듈이 대신 낀다. */
        val TRUSTED_ONLY = OpsWriteGuard { actor, _, _ ->
            if (!(actor.kind == "system" && actor.trusted && actor.via in listOf("cli", "migration"))) throw NotPermitted("운영 설정을 쓸 수 없는 주체")
        }
    }
}

/** 운영 설정이 바뀌었다(트랜잭션 안에서 한 번). */
class OpsSettingsChanged(val tenantId: String?, val changes: Map<String, Pair<Any?, Any?>>, val via: String)

class UnknownSetting(message: String, fields: FieldErrors = emptyMap()) : Rejected(message, fields = fields) {
    constructor(name: String) : this("등록부 밖 이름: $name", mapOf(name to listOf("unknown_setting")))

    override val defaultCode: String get() = "unknown_setting"
}

private class Snapshot(val global: Map<String, Any?>, val tenant: Map<String, Any?>)

/** 읽기·쓰기. 스냅숏 범위는 [scope]. */
class OpsSettingsService(
    private val em: EntityManager,
    transactions: PlatformTransactionManager,
    private val declarations: OpsDeclarations,
    private val tenants: TenantContext = TenantContext.NONE,
    private val guard: OpsWriteGuard = OpsWriteGuard.TRUSTED_ONLY,
    private val events: ApplicationEventPublisher? = null,
) {
    private val tx = TransactionTemplate(transactions)

    private class ScopeState(val snapshots: MutableMap<String?, Snapshot> = HashMap(), var dropped: Boolean = false)

    private val scopes = ThreadLocal<ArrayDeque<ScopeState>?>()

    /** 범위 안 첫 `get()` 이 그 테넌트의 행을 한 번 읽는다. 중첩 가능, 쓰기가 값을 바꾸면 이 범위 전부가 DB 읽기로 돌아선다. */
    fun <R> scope(block: () -> R): R {
        val stack = scopes.get() ?: ArrayDeque<ScopeState>().also { scopes.set(it) }
        stack.addLast(ScopeState())
        try {
            return block()
        } finally {
            stack.removeLast()
            if (stack.isEmpty()) scopes.remove()
        }
    }

    fun <T : Any> get(setting: OpsSetting<T>): T = resolve(setting).value

    class Resolved<T : Any>(val value: T, val stored: Any?, val source: String)

    /** 값·저장 모양·출처(`tenant`·`global`·`default`). */
    fun <T : Any> resolve(setting: OpsSetting<T>, tenantKey: String? = tenants.currentId()): Resolved<T> {
        val snapshot = snapshot(tenantKey)
        val order = if (setting.scope == OpsScope.TENANT && tenantKey != null) {
            listOf("tenant" to snapshot.tenant, "global" to snapshot.global)
        } else {
            listOf("global" to snapshot.global)
        }
        for ((source, values) in order) {
            if (setting.name !in values) continue
            try {
                return Resolved(setting.kind.load(values[setting.name]), values[setting.name], source)
            } catch (error: OpsValueError) {
                log.warn("운영 설정 {} 의 {} 값이 지금 선언 밖이다({}) — 다음 단계로", setting.name, source, error.reason)
            }
        }
        return Resolved(setting.default, setting.kind.dump(setting.default), "default")
    }

    private fun snapshot(tenantKey: String?): Snapshot {
        val state = scopes.get()?.lastOrNull()
        if (state != null && !state.dropped) state.snapshots[tenantKey]?.let { return it }
        val loaded = read(tenantKey)
        if (state != null && !state.dropped) state.snapshots[tenantKey] = loaded
        return loaded
    }

    private fun read(tenantKey: String?): Snapshot {
        val rows = em.createQuery("select r from OpsSettingsRow r where r.scopeKey in (:keys)", OpsSettingsRow::class.java)
            .setParameter("keys", listOfNotNull(GLOBAL_SCOPE_KEY, tenantKey)).resultList
        return Snapshot(
            rows.firstOrNull { it.scopeKey == GLOBAL_SCOPE_KEY }?.values.orEmpty(),
            rows.firstOrNull { it.scopeKey == tenantKey }?.values.orEmpty(),
        )
    }

    /**
     * 값 쓰기. 한 트랜잭션: 선언·형식 검사(하나라도 틀리면 아무것도 안 바꾼다) → 주체 판정 → 전역 행 잠금(첫 테넌트 쓰기의 경합을 줄 세운다) →
     * 바뀐 이름만 `version+1`·이력 → 신호. 값이 하나도 안 바뀌면 아무것도 쓰지 않는다. 테넌트가 null 이면 전역 값이다.
     */
    fun update(actor: OpsActor, values: Map<String, Any?>, tenantId: String?, reason: String) {
        if (values.isEmpty()) throw InvalidArgs("바꿀 값이 없다", fields = mapOf("values" to listOf("required")))
        val stored = LinkedHashMap<String, Any>()
        for ((name, raw) in values) {
            val setting = declarations[name] ?: throw UnknownSetting(name)
            if (tenantId != null && setting.scope == OpsScope.GLOBAL) throw InvalidArgs("전역 전용 설정", fields = mapOf(name to listOf("global_only")))
            @Suppress("UNCHECKED_CAST")
            val kind = setting.kind as OpsKind<Any>
            val value = try {
                kind.load(raw)
            } catch (error: OpsValueError) {
                throw InvalidArgs("값이 선언에 맞지 않는다", fields = mapOf(name to listOf(error.reason)))
            }
            guard.check(actor, setting, tenantId)
            stored[name] = kind.dump(value)
        }
        tx.executeWithoutResult {
            val global = em.createQuery("select r from OpsSettingsRow r where r.scopeKey = :k", OpsSettingsRow::class.java)
                .setParameter("k", GLOBAL_SCOPE_KEY).setLockMode(LockModeType.PESSIMISTIC_WRITE).resultList.singleOrNull()
                ?: throw KitOpsNotMigrated()
            val scopeKey = tenantId ?: GLOBAL_SCOPE_KEY
            val row = if (tenantId == null) {
                global
            } else {
                em.createQuery("select r from OpsSettingsRow r where r.scopeKey = :k", OpsSettingsRow::class.java)
                    .setParameter("k", scopeKey).setLockMode(LockModeType.PESSIMISTIC_WRITE).resultList.singleOrNull()
                    ?: OpsSettingsRow(null, scopeKey, tenantId, emptyMap(), 0).also { em.persist(it) }
            }
            val merged = LinkedHashMap(row.values)
            val changes = LinkedHashMap<String, Pair<Any?, Any?>>()
            for ((name, after) in stored) {
                val before = merged[name]
                if (before != null && MAPPER.writeValueAsString(before) == MAPPER.writeValueAsString(after)) continue // JSON 을 오간 숫자(Int·Long)는 같은 값이다
                changes[name] = before to after
                merged[name] = after
            }
            if (changes.isEmpty()) return@executeWithoutResult
            row.values = merged
            row.version += 1
            val at = KitClock.now()
            for ((name, change) in changes) {
                em.persist(
                    OpsSettingChange(
                        null, scopeKey, tenantId, name, change.first?.let(MAPPER::writeValueAsString), change.second?.let(MAPPER::writeValueAsString),
                        "", actor.sub, actor.via, reason, at,
                    ),
                )
            }
            em.flush()
            scopes.get()?.forEach { it.dropped = true; it.snapshots.clear() } // 지금 범위와 바깥 범위 전부 — 이후 get() 은 DB 에서 읽는다
            events?.publishEvent(OpsSettingsChanged(tenantId, changes, actor.via))
        }
    }
}

/** 표가 없거나 전역 행이 없다 — 쓰기는 409 `ops_not_migrated`. */
class KitOpsNotMigrated : kr.co.sandcorp.kit.core.errors.Conflict("운영 설정 표가 준비되지 않았다(전역 행 없음)", code = "ops_not_migrated")
