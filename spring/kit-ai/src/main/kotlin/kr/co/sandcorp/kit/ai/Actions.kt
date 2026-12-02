package kr.co.sandcorp.kit.ai

import jakarta.persistence.EntityManager
import kr.co.sandcorp.kit.core.errors.KitConfigError
import kr.co.sandcorp.kit.core.scopes.Scopes
import kr.co.sandcorp.kit.core.tenancy.Principal
import kr.co.sandcorp.kit.core.tenancy.TenantOwned
import kr.co.sandcorp.kit.core.tenancy.TenantRuntime
import org.hibernate.Hibernate
import java.lang.reflect.Field
import java.lang.reflect.Method
import java.security.MessageDigest
import java.util.concurrent.ConcurrentHashMap

/** 실행 문맥 — 실행 주체(kind=ai, 스코프는 근원의 실효 스코프)와 멱등 키(= 제안 id)·제안. */
class ActionContext(val principal: Principal, val executionKey: String, val proposal: Proposal)

/**
 * 승인 큐의 실행 단위(spec/modules/ai.md 「Action」).
 * [execute] 는 같은 [ActionContext.executionKey] 로 다시 불려도 외부 효과가 한 번이어야 한다.
 * [target] 은 제안이 가리키는 행(없으면 null) — 실행 직전 판([TargetStore.versionOf])이 만들 때와 다르면 `target_changed`.
 * [draftField] 는 사람이 승인 때 고친 초안(`draft_text`)이 들어갈 payload 키. [approval] 이 `"human"` 이면 규칙 mode 가 auto 여도 사람 승인.
 */
class Action(
    val key: String,
    val scope: String,
    val execute: (ActionContext, Map<String, Any?>) -> Any?,
    val target: ((Map<String, Any?>) -> Any?)? = null,
    val preview: ((Map<String, Any?>) -> Any?)? = null,
    val approval: String? = null,
    val draftField: String? = null,
    val description: String = "",
) {
    init {
        if (!Scopes.isScope(scope)) throw KitConfigError("action $key: 구체 스코프가 아니다 '$scope'")
        if (approval != null && approval != "human") throw KitConfigError("action $key: approval 은 human 뿐이다")
    }

    fun targetOf(payload: Map<String, Any?>): Any? = target?.invoke(payload)

    fun shown(payload: Map<String, Any?>): Any? = preview?.invoke(payload) ?: payload
}

class UnknownAction(key: String) : RuntimeException(key)

/** 동작 키 → 동작. 같은 키를 다른 동작으로 다시 걸면 등록 오류. */
class ActionRegistry {
    private val actions = ConcurrentHashMap<String, Action>()

    fun register(action: Action): Action {
        val before = actions.putIfAbsent(action.key, action)
        if (before != null && before !== action) throw KitConfigError("동작 키가 겹친다: ${action.key}")
        return action
    }

    fun find(key: String): Action = actions[key] ?: throw UnknownAction(key)

    fun all(): List<Action> = actions.values.sortedBy { it.key }
}

/** 제안 대상 행 — `target_type`(엔티티 이름)·`target_id` 로 찾고, 판을 잰다. */
class TargetStore(private val em: EntityManager) {
    fun typeOf(row: Any): String = Hibernate.getClass(row).let { em.metamodel.entity(it).name }

    fun idOf(row: Any): String = em.entityManagerFactory.persistenceUnitUtil.getIdentifier(row).toString()

    /** 문맥 테넌트의 행 하나. 다른 테넌트 행은 없는 것과 같다. */
    fun fetch(type: String, id: String): Any? {
        val entity = em.metamodel.entities.firstOrNull { it.name == type } ?: return null
        val key: Any = when (entity.idType.javaType) {
            Long::class.java, Long::class.javaObjectType -> id.toLongOrNull() ?: return null
            Int::class.java, Int::class.javaObjectType -> id.toIntOrNull() ?: return null
            else -> id
        }
        val row = em.find(entity.javaType, key) ?: return null
        val owner = (row as? TenantOwned)?.ownerTenantId
        if (owner != null && owner != TenantRuntime.current().id) return null
        return row
    }

    private fun read(row: Any, name: String): Any? {
        val attribute = em.metamodel.entity(Hibernate.getClass(row)).attributes.firstOrNull { it.name == name } ?: return null
        return when (val member = attribute.javaMember) {
            is Field -> member.also { it.isAccessible = true }.get(row)
            is Method -> member.also { it.isAccessible = true }.invoke(row)
            else -> null
        }
    }

    /** 대상의 판. `version` 정수 → `updatedAt` → 열 값 전체의 해시(어느 열이 바뀌어도 다르다). 사라졌으면 `gone`. */
    fun versionOf(row: Any?): String {
        if (row == null) return ""
        val type = typeOf(row)
        em.flush()
        val fresh = fetch(type, idOf(row)) ?: return "gone"
        em.refresh(fresh)
        (read(fresh, "version") as? Number)?.let { return "v${it.toLong()}" }
        read(fresh, "updatedAt")?.let { return it.toString() }
        val entity = em.metamodel.entity(Hibernate.getClass(fresh))
        val values = entity.singularAttributes.filter { !it.isAssociation }.sortedBy { it.name }.joinToString("|") { "${it.name}=${read(fresh, it.name)}" }
        return "h" + MessageDigest.getInstance("SHA-256").digest(values.toByteArray()).joinToString("") { "%02x".format(it) }.take(32)
    }
}
