package kr.co.sandcorp.kit.audit

import jakarta.persistence.EntityManager
import kr.co.sandcorp.kit.core.errors.KitConfigError
import kr.co.sandcorp.kit.core.listing.ReadScope
import kr.co.sandcorp.kit.core.listing.Secret
import kr.co.sandcorp.kit.core.listing.camelOf
import kr.co.sandcorp.kit.core.scopes.Scopes
import kr.co.sandcorp.kit.core.tenancy.TenantScoped
import org.hibernate.boot.Metadata
import org.hibernate.boot.spi.BootstrapContext
import org.hibernate.engine.spi.SessionFactoryImplementor
import org.hibernate.event.service.spi.EventListenerRegistry
import org.hibernate.event.spi.EventType
import org.hibernate.event.spi.PostDeleteEvent
import org.hibernate.event.spi.PostDeleteEventListener
import org.hibernate.event.spi.PostInsertEvent
import org.hibernate.event.spi.PostInsertEventListener
import org.hibernate.event.spi.PostUpdateEvent
import org.hibernate.event.spi.PostUpdateEventListener
import org.hibernate.integrator.spi.Integrator
import org.hibernate.persister.entity.EntityPersister
import kotlin.reflect.full.findAnnotation
import kotlin.reflect.full.memberProperties

/** 추적하는 모델 하나 — [fields] 는 감사 `changes` 의 키(snake_case), [properties] 는 같은 순서의 모델 속성(camelCase). */
class Tracked(val type: Class<*>, val label: String, val fields: List<String>) {
    val properties: List<String> = fields.map(::camelOf)

    private fun property(index: Int) = type.kotlin.memberProperties.firstOrNull { it.name == properties[index] }

    fun secret(index: Int): Boolean = property(index)?.findAnnotation<Secret>() != null

    fun readScope(index: Int): String? = property(index)?.findAnnotation<ReadScope>()?.value
}

/** 감사가 이벤트의 끝이라 이 모듈이 부르는 곳은 정적 보관소 하나다 — Hibernate 통합기(`AuditIntegrator`)가 읽는다. */
object AuditRuntime {
    @Volatile
    var recorder: AuditRecorder? = null

    @Volatile
    var tracking: AuditTracking? = null
}

/**
 * `track(model, fields, exclude, label)`(spec/modules/audit.md 「추적」). **기본 거부** — 선언한 `fields` 만 남기고, 비었거나
 * `exclude` 가 선언 밖이거나 남는 열이 없으면 시작 오류다. 저장·삭제 때 바뀐 필드를 업무와 같은 트랜잭션의 감사 행으로 쓴다.
 */
class AuditTracking(private val em: EntityManager) {
    private val byType = LinkedHashMap<Class<*>, Tracked>()
    private val byLabel = LinkedHashMap<String, Tracked>()

    @Synchronized
    fun track(type: Class<*>, fields: List<String>, exclude: Collection<String> = emptyList(), label: String? = null) {
        val name = label ?: type.simpleName.lowercase()
        byLabel[name]?.let { if (it.type != type) throw KitConfigError("감사 label '$name' 이 두 모델에 쓰였다") }
        if (fields.isEmpty()) throw KitConfigError("track(${type.simpleName}): 남길 열을 fields 로 선언해야 한다(기본 거부)")
        (exclude.toSet() - fields.toSet()).takeIf { it.isNotEmpty() }?.let { throw KitConfigError("track(${type.simpleName}): exclude ${it.sorted()} 는 fields 에 선언하지 않은 필드다") }
        val chosen = fields.filter { it !in exclude }
        if (chosen.isEmpty()) throw KitConfigError("track(${type.simpleName}): exclude 가 fields 를 모두 덮어 남는 열이 없다")
        val entity = em.metamodel.entity(type)
        for (field in chosen) {
            val attribute = runCatching { entity.getAttribute(camelOf(field)) }.getOrNull() ?: throw KitConfigError("track(${type.simpleName}): 필드 '$field' 가 없다")
            if (attribute.isCollection) throw KitConfigError("track(${type.simpleName}): '$field' 는 열이 아니다")
        }
        Tracked(type, name, chosen).also { byType[type] = it; byLabel[name] = it }
    }

    @Synchronized
    fun of(type: Class<*>): Tracked? = byType[type]

    @Synchronized
    fun byLabel(label: String): Tracked? = byLabel[label]

    @Synchronized
    fun labelOf(type: Class<*>): String = byType[type]?.label ?: type.simpleName.lowercase()
}

/** Hibernate 통합기 — 추적하는 모델의 저장·수정·삭제를 [AuditRecorder] 로 남긴다(같은 트랜잭션). */
class AuditIntegrator : Integrator {
    override fun integrate(metadata: Metadata, bootstrapContext: BootstrapContext, sessionFactory: SessionFactoryImplementor) {
        val registry = checkNotNull(sessionFactory.serviceRegistry.getService(EventListenerRegistry::class.java))
        val listener = TrackingListener()
        registry.appendListeners(EventType.POST_INSERT, listener)
        registry.appendListeners(EventType.POST_UPDATE, listener)
        registry.appendListeners(EventType.POST_DELETE, listener)
    }
}

private class TrackingListener : PostInsertEventListener, PostUpdateEventListener, PostDeleteEventListener {
    override fun requiresPostCommitHandling(persister: EntityPersister): Boolean = false

    private fun tracked(persister: EntityPersister): Tracked? = AuditRuntime.tracking?.of(persister.mappedClass)

    private fun value(session: org.hibernate.engine.spi.SharedSessionContractImplementor, raw: Any?): Any? {
        if (raw == null) return null
        return if (session.factory.runtimeMetamodels.mappingMetamodel.findEntityDescriptor(org.hibernate.Hibernate.getClass(raw)) != null) {
            (session as org.hibernate.Session).getIdentifier(raw)
        } else {
            raw
        }
    }

    private fun tenantOf(entity: Any): String? = (entity as? TenantScoped)?.tenantId?.takeIf { it.isNotEmpty() }

    private fun write(tracked: Tracked, entity: Any, id: Any?, action: String, changes: Map<String, Pair<Any?, Any?>>) {
        if (changes.isEmpty()) return
        val recorder = AuditRuntime.recorder ?: return
        recorder.recordChange("${tracked.label}.$action", tracked.label, id, changes, tenantId = tenantOf(entity) ?: kr.co.sandcorp.kit.core.tenancy.TenantRuntime.currentOrNull()?.id)
    }

    override fun onPostInsert(event: PostInsertEvent) {
        val tracked = tracked(event.persister) ?: return
        val names = event.persister.propertyNames
        val changes = LinkedHashMap<String, Pair<Any?, Any?>>()
        tracked.fields.forEachIndexed { i, field ->
            val at = names.indexOf(tracked.properties[i])
            changes[field] = (if (tracked.secret(i)) AuditJson.MASK else null) to if (tracked.secret(i)) AuditJson.MASK else value(event.session, event.state[at])
        }
        write(tracked, event.entity, event.id, "created", changes)
    }

    override fun onPostUpdate(event: PostUpdateEvent) {
        val tracked = tracked(event.persister) ?: return
        val names = event.persister.propertyNames
        val changes = LinkedHashMap<String, Pair<Any?, Any?>>()
        tracked.fields.forEachIndexed { i, field ->
            val at = names.indexOf(tracked.properties[i])
            val before = value(event.session, event.oldState?.get(at))
            val after = value(event.session, event.state[at])
            if (AuditJson.jsonable(before) != AuditJson.jsonable(after)) {
                changes[field] = if (tracked.secret(i)) (AuditJson.MASK to AuditJson.MASK) else (before to after)
            }
        }
        write(tracked, event.entity, event.id, "updated", changes)
    }

    override fun onPostDelete(event: PostDeleteEvent) {
        val tracked = tracked(event.persister) ?: return
        val names = event.persister.propertyNames
        val changes = LinkedHashMap<String, Pair<Any?, Any?>>()
        tracked.fields.forEachIndexed { i, field ->
            val at = names.indexOf(tracked.properties[i])
            changes[field] = if (tracked.secret(i)) (AuditJson.MASK to AuditJson.MASK) else (value(event.session, event.deletedState[at]) to null)
        }
        write(tracked, event.entity, event.id, "deleted", changes)
    }
}

/** 타임라인 항목(spec/modules/audit.md 「조회」) — 오래된 것부터. */
class HistoryItem(
    val at: java.time.Instant,
    val actor: Map<String, String>,
    val via: String,
    val action: String,
    val changes: Map<String, List<Any?>>,
    val aiDraft: Any?,
    val actionLabel: String,
    val labels: Map<String, String>,
    val shown: Map<String, List<Any?>>,
) {
    fun toMap(): Map<String, Any?> = linkedMapOf(
        "at" to AuditJson.formatAt(at), "actor" to actor, "via" to via, "action" to action, "changes" to changes, "ai_draft" to aiDraft,
        "action_label" to actionLabel, "labels" to labels, "shown" to shown,
    )
}

/** 객체 이력 — 문맥 테넌트의 `kind=change` 행만, 보는 주체가 읽을 수 없는 필드는 `changes` 에서 키째 뺀다. */
class AuditHistory(private val em: EntityManager, private val tracking: AuditTracking) {
    fun history(label: String, id: String, scopes: Set<String>): List<HistoryItem> {
        val tracked = tracking.byLabel(label) ?: throw kr.co.sandcorp.kit.core.errors.NotFound("추적하는 대상이 아니다")
        val tenant = kr.co.sandcorp.kit.core.tenancy.TenantRuntime.currentOrNull()?.id ?: return emptyList()
        val hidden = tracked.fields.withIndex().filter { (i, _) -> tracked.readScope(i)?.let { !Scopes.has(scopes, it) } == true }.map { it.value }.toSet()
        val rows = em.createQuery(
            "select e from AuditEvent e where e.kind = 'change' and e.tenantId = :t and e.targetType = :type and e.targetId = :id order by e.at, e.id",
            AuditEvent::class.java,
        ).setParameter("t", tenant).setParameter("type", label).setParameter("id", id).resultList
        return rows.map { row ->
            @Suppress("UNCHECKED_CAST")
            val changes = (AuditRecorder.MAPPER.readValue(row.changes, Map::class.java) as Map<String, List<Any?>>).filterKeys { it !in hidden }
            HistoryItem(
                row.at, mapOf("sub" to row.actorSub, "kind" to row.actorKind, "display" to row.actorDisplay), row.via, row.action, changes, null,
                row.action, changes.keys.associateWith { it }, changes,
            )
        }
    }
}

/** 해시 사슬 끊김 검사(`kit_audit_verify`) — 사슬마다 `(이름, 행 수, 첫 끊김 또는 null)`. */
class AuditVerifier(private val em: EntityManager) {
    class Break(val chain: String, val seq: Long, val reason: String) {
        override fun toString() = "$chain #$seq: $reason"
    }

    class Chain(val name: String, val count: Long, val broken: Break?)

    @Suppress("UNCHECKED_CAST")
    fun verify(only: String? = null): List<Chain> {
        val heads = em.createQuery("select h from AuditChainHead h", AuditChainHead::class.java).resultList.associateBy { it.chain }
        val names = (heads.keys + em.createQuery("select distinct e.chain from AuditEvent e where e.chain <> ''", String::class.java).resultList).toSortedSet()
        return names.filter { only == null || it == only }.map { name ->
            val rows = em.createQuery("select e from AuditEvent e where e.chain = :c order by e.chainSeq", AuditEvent::class.java).setParameter("c", name).resultList
            var expectedPrev = AuditJson.GENESIS
            var seq = 0L
            var broken: Break? = null
            for (row in rows) {
                seq++
                if (row.chainSeq != seq) { broken = Break(name, seq, "칸 번호가 ${row.chainSeq} — 앞 행이 빠졌다"); break }
                if (row.prevHash != expectedPrev) { broken = Break(name, seq, "prev_hash 가 앞 행의 row_hash 와 다르다"); break }
                val input = AuditRecorder.hashInput(
                    AuditRow(
                        row.id, row.kind, row.tenantId, row.at, Actor(row.actorSub, row.actorKind, row.actorDisplay, row.via), row.action, row.targetType, row.targetId,
                        AuditRecorder.MAPPER.readValue(row.changes, Map::class.java) as Map<String, Any?>, AuditRecorder.MAPPER.readValue(row.meta, Map::class.java) as Map<String, Any?>,
                        row.requestId, row.ip, row.result, row.chain, row.chainSeq, row.prevHash, row.rowHash,
                    ),
                )
                if (AuditJson.rowHash(input) != row.rowHash) { broken = Break(name, seq, "row_hash 가 내용과 다르다 — 행이 바뀌었다"); break }
                expectedPrev = row.rowHash
            }
            if (broken == null) {
                val head = heads[name]
                broken = when {
                    head == null -> Break(name, seq, "사슬 머리가 없다")
                    head.lastSeq != seq || head.lastHash != expectedPrev -> Break(name, head.lastSeq, "머리는 #${head.lastSeq} 인데 행은 #$seq 까지 — 끝 행이 빠졌다")
                    else -> null
                }
            }
            Chain(name, seq, broken)
        }
    }
}
