package kr.co.sandcorp.kit.core.tenancy

import jakarta.persistence.Column
import jakarta.persistence.MappedSuperclass
import kr.co.sandcorp.kit.core.errors.CrossTenantReference
import kr.co.sandcorp.kit.core.errors.NoTenantContext
import org.hibernate.Interceptor
import org.hibernate.Hibernate
import org.hibernate.annotations.Filter
import org.hibernate.annotations.FilterDef
import org.hibernate.annotations.ParamDef
import org.hibernate.type.ManyToOneType
import org.hibernate.type.Type

const val TENANT_FILTER = "kitTenant"

/**
 * 테넌트로 갈리는 모델의 바탕. 기본 조회(JPQL·Criteria·컬렉션)는 Hibernate 필터가 문맥 테넌트로 거르고(문맥이 없으면 예외),
 * 저장은 [TenantGuard] 가 테넌트·FK 대상을 검사한다. `find()`(ID 직접 조회)에는 필터가 걸리지 않으므로 [Scoped.getScoped] 가
 * 테넌트를 다시 비교한다.
 */
@MappedSuperclass
@FilterDef(name = TENANT_FILTER, defaultCondition = "tenant_id = :tenantId", autoEnabled = true, parameters = [ParamDef(name = "tenantId", type = String::class, resolver = CurrentTenantId::class)])
@Filter(name = TENANT_FILTER, condition = "tenant_id = :tenantId")
abstract class TenantScoped : TenantOwned {
    @Column(name = "tenant_id", length = 26, nullable = false)
    open var tenantId: String = ""

    override val ownerTenantId: String? get() = tenantId
}

/**
 * 테넌트 모델의 컬렉션(`@OneToMany`·`@ManyToMany`)은 엔티티 필터가 걸리지 않는다 — 컬렉션에 `@Filter(name = TENANT_FILTER)` 를
 * 달아야 역참조도 문맥 테넌트의 행만 낸다. 빠진 곳을 시작 때 찾는다(Django 의 시스템 점검에 해당).
 */
object TenantModelCheck {
    fun problems(entityManager: jakarta.persistence.EntityManager): List<String> = entityManager.metamodel.entities.flatMap { entity ->
        entity.pluralAttributes.mapNotNull { attribute ->
            val element = attribute.elementType.javaType
            val member = attribute.javaMember as? java.lang.reflect.AnnotatedElement
            val filtered = member?.getAnnotationsByType(Filter::class.java)?.any { it.name == TENANT_FILTER } == true
            if (TenantScoped::class.java.isAssignableFrom(element) && !filtered) "${entity.javaType.simpleName}.${attribute.name}: @Filter(name = TENANT_FILTER) 가 없다" else null
        }
    }
}

/**
 * 교차 테넌트 FK 가 생기지 않는다는 불변식을 지키는 Hibernate 인터셉터(spec/modules/core.md 「TenantScoped」 ①).
 * 저장 때 테넌트를 문맥으로 채우거나(비었을 때) 다르면 거부하고, 이미 있는 행은 문맥 테넌트의 것만 고칠 수 있으며,
 * 연관(FK) 대상의 테넌트가 문맥과 다르면 [CrossTenantReference].
 */
class TenantGuard : Interceptor {
    private val tenantIdProperty = "tenantId"

    override fun onPersist(entity: Any, id: Any?, state: Array<Any?>, propertyNames: Array<String>, types: Array<Type>): Boolean {
        if (entity !is TenantOwned) return false
        var changed = false
        if (entity is TenantScoped) {
            val i = propertyNames.indexOf(tenantIdProperty)
            val tenant = TenantRuntime.current().id
            val given = state[i] as String?
            if (given.isNullOrEmpty()) {
                state[i] = tenant
                entity.tenantId = tenant
                changed = true
            } else if (given != tenant) {
                throw CrossTenantReference("tenant: 문맥 테넌트와 다른 테넌트로 저장할 수 없다")
            }
        }
        checkReferences(state, propertyNames, types, TenantRuntime.currentOrNull()?.id ?: return changed)
        return changed
    }

    override fun onFlushDirty(
        entity: Any, id: Any?, currentState: Array<Any?>, previousState: Array<Any?>?, propertyNames: Array<String>, types: Array<Type>,
    ): Boolean {
        if (entity !is TenantOwned) return false
        val tenant = TenantRuntime.current().id
        if (entity is TenantScoped && previousState != null) {
            val i = propertyNames.indexOf(tenantIdProperty)
            if (previousState[i] != tenant) throw CrossTenantReference("pk: 다른 테넌트의 행을 고칠 수 없다")
            if (currentState[i] != tenant) throw CrossTenantReference("tenant: 테넌트는 바꿀 수 없다")
        }
        checkReferences(currentState, propertyNames, types, tenant)
        return false
    }

    override fun onRemove(entity: Any, id: Any?, state: Array<Any?>?, propertyNames: Array<String>?, types: Array<Type>?) {
        if (entity is TenantScoped && entity.tenantId != TenantRuntime.current().id) throw CrossTenantReference("pk: 다른 테넌트의 행을 지울 수 없다")
    }

    private fun checkReferences(state: Array<Any?>, names: Array<String>, types: Array<Type>, tenant: String) {
        for (i in types.indices) {
            if (types[i] !is ManyToOneType) continue
            val target = state[i]?.let { Hibernate.unproxy(it) } as? TenantOwned ?: continue
            val owner = target.ownerTenantId
            if (owner != null && owner != tenant) throw CrossTenantReference("${names[i]}: 다른 테넌트의 행을 가리킬 수 없다")
        }
    }
}
