package kr.co.sandcorp.kit.core.tenancy

import jakarta.persistence.EntityManager
import jakarta.persistence.metamodel.Attribute
import kr.co.sandcorp.kit.core.errors.CrossTenantReference
import kr.co.sandcorp.kit.core.errors.InvalidArgs
import kr.co.sandcorp.kit.core.errors.KitConfigError
import kr.co.sandcorp.kit.core.errors.NotFound
import org.hibernate.Session

/** `unscoped()` 의 감사 이음매 — 감사 모듈(`kit-audit`)이 `core.unscoped` 를 남기는 구현을 낸다. */
fun interface UnscopedAudit {
    fun record(entity: String, reason: String)
}

/**
 * 테넌트 행의 명시적 조회·대량 변경 길(spec/modules/core.md 「TenantScoped」 ①–③). 벌크 쓰기·네이티브 쿼리는 이 길로만 한다
 * (`ArchitectureTest` 가 다른 길을 막는다).
 */
class Scoped(private val em: EntityManager, private val audit: UnscopedAudit? = null) {
    /** 문맥 테넌트의 행 하나. 다른 테넌트의 id 는 없는 것과 같다([NotFound]). */
    fun <T : TenantScoped> getScoped(type: Class<T>, id: Any): T {
        val tenant = TenantRuntime.current().id
        val row = em.find(type, id)
        if (row == null || row.tenantId != tenant) throw NotFound("없는 행")
        return row
    }

    /** 관리자 전용 우회 — 테넌트로 거르지 않는 조회. 부를 때마다 감사 1건, 까닭이 비면 [InvalidArgs]. */
    fun <T : TenantScoped, R> unscoped(type: Class<T>, reason: String, block: (List<T>) -> R): R {
        if (reason.isBlank()) throw InvalidArgs("unscoped() 에는 까닭이 필요하다", fields = mapOf("reason" to listOf("required")))
        val recorder = audit ?: throw KitConfigError("unscoped() 는 감사(kit-audit)가 있어야 쓴다")
        recorder.record(type.name, reason)
        return withoutFilter { block(em.createQuery("select e from ${entityName(type)} e", type).resultList) }
    }

    /** 필터를 끈 전체 조회(감사 없음) — 모듈 안·시험용. */
    internal fun <T : TenantScoped> baseList(type: Class<T>): List<T> =
        withoutFilter { em.createQuery("select e from ${entityName(type)} e", type).resultList }

    private fun <R> withoutFilter(block: () -> R): R {
        val session = em.unwrap(Session::class.java)
        session.disableFilter(TENANT_FILTER)
        try {
            return block()
        } finally {
            session.enableFilter(TENANT_FILTER)
        }
    }

    /**
     * `update E e set … where e.id in :ids and e.tenantId = :tenant`. 연관 값은 같은 테넌트의 행(또는 그 id)만, 테넌트 자체는 바꿀 수 없다.
     * 다른 테넌트의 행은 0건으로 센다.
     */
    fun <T : TenantScoped> update(type: Class<T>, ids: Collection<Any>, values: Map<String, Any?>): Int {
        val tenant = TenantRuntime.current().id
        if ("tenantId" in values || "tenant" in values) throw CrossTenantReference("tenant: 테넌트는 바꿀 수 없다")
        val entity = em.metamodel.entity(type)
        val bound = LinkedHashMap<String, Any?>()
        for ((name, value) in values) {
            val attribute = entity.getAttribute(name)
            bound[name] = if (attribute.persistentAttributeType == Attribute.PersistentAttributeType.MANY_TO_ONE) reference(attribute.javaType, value, tenant) else value
        }
        val assignments = bound.keys.withIndex().joinToString(", ") { (i, name) -> "e.$name = :v$i" }
        val query = em.createQuery("update ${entityName(type)} e set $assignments where e.id in :ids and e.tenantId = :tenant")
        bound.values.forEachIndexed { i, value -> query.setParameter("v$i", value) }
        return query.setParameter("ids", ids).setParameter("tenant", tenant).executeUpdate()
    }

    /** 고쳐 저장 — 행마다 [TenantGuard] 가 테넌트·FK 를 검사한다. 모두 문맥 테넌트의 저장된 행이어야 한다. */
    fun <T : TenantScoped> bulkUpdate(rows: Collection<T>): Int {
        val merged = rows.map { em.merge(it) }
        em.flush()
        return merged.size
    }

    /** 새 행을 한꺼번에 저장 — 테넌트가 비면 문맥 테넌트로 채우고, 다르면 거부한다. */
    fun <T : TenantScoped> bulkCreate(rows: Collection<T>): List<T> {
        rows.forEach { em.persist(it) }
        em.flush()
        return rows.toList()
    }

    private fun reference(target: Class<*>, value: Any?, tenant: String): Any? {
        if (value == null) return null
        val row = (if (target.isInstance(value)) value else em.find(target, value)) as? TenantOwned ?: throw CrossTenantReference("다른 테넌트의 행을 가리킬 수 없다")
        val owner = row.ownerTenantId
        if (owner != null && owner != tenant) throw CrossTenantReference("다른 테넌트의 행을 가리킬 수 없다")
        return row
    }

    private fun entityName(type: Class<*>): String = em.metamodel.entity(type).name
}
