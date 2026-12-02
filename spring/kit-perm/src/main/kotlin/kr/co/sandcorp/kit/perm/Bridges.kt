package kr.co.sandcorp.kit.perm

import jakarta.persistence.EntityManager
import jakarta.servlet.http.HttpServletRequest
import jakarta.servlet.http.HttpServletResponse
import kr.co.sandcorp.kit.core.tenancy.Principal
import org.springframework.security.access.PermissionEvaluator
import org.springframework.security.core.Authentication
import org.springframework.web.method.HandlerMethod
import org.springframework.web.servlet.HandlerInterceptor
import java.io.Serializable

/** 「타입 이름 + ID」를 객체로 푼다 — 못 풀면 null(호출한 쪽이 거부한다). */
fun interface TargetResolver {
    fun resolve(type: String, id: Serializable): Any?
}

/** 엔티티 단순 이름(또는 전체 이름)과 ID 로 JPA 엔티티를 찾는다. 이름이 겹치거나 없으면 null — 기본 거부로 이어진다. */
class JpaTargetResolver(private val em: EntityManager) : TargetResolver {
    override fun resolve(type: String, id: Serializable): Any? {
        val matches = em.metamodel.entities.filter { it.name == type || it.javaType?.name == type }
        val entity = matches.singleOrNull() ?: return null
        val java = entity.javaType ?: return null
        val key = coerce(id, entity.idType.javaType) ?: return null
        return em.find(java, key)
    }

    private fun coerce(id: Serializable, type: Class<*>): Any? {
        if (type.isInstance(id)) return id
        val text = id.toString()
        return when (type) {
            Long::class.javaObjectType, Long::class.javaPrimitiveType -> text.toLongOrNull()
            Int::class.javaObjectType, Int::class.javaPrimitiveType -> text.toIntOrNull()
            String::class.java -> text
            java.util.UUID::class.java -> runCatching { java.util.UUID.fromString(text) }.getOrNull()
            else -> null
        }
    }
}

/**
 * Spring Security `PermissionEvaluator` — `hasPermission(#booking, 'booking.update')` 이 [Perm.check] 와 같은 판단을 한다
 * (스코프 → 객체 규칙 → 테넌트). 판단만 하고 기록하지 않는다. 인증 객체의 주체([Authentication.getPrincipal])가 [Principal] 이어야 한다.
 */
class KitPermissionEvaluator(
    private val perm: Perm,
    private val principalOf: (Authentication) -> Principal? = { it.principal as? Principal },
    private val targets: TargetResolver = TargetResolver { _, _ -> null },
) : PermissionEvaluator {
    override fun hasPermission(authentication: Authentication, targetDomainObject: Any?, permission: Any): Boolean {
        val principal = principalOf(authentication) ?: return false
        return perm.check(principal, permission as? String ?: return false, targetDomainObject) is Decision.Allowed
    }

    /**
     * 객체를 싣지 못한 호출(`targetId`·`targetType`)은 [targets] 로 대상을 풀어 객체 방식과 같은 판단을 한다.
     * 풀 수 없으면(해석기 없음·없는 타입·없는 행) 거부한다 — 객체 규칙과 테넌트를 건너뛰고 스코프만으로 허가하지 않는다.
     */
    override fun hasPermission(authentication: Authentication, targetId: Serializable, targetType: String, permission: Any): Boolean {
        val target = targets.resolve(targetType, targetId) ?: return false
        return hasPermission(authentication, target, permission)
    }
}

/**
 * `@RequireScope` 를 단 컨트롤러 메서드(또는 클래스)의 요청을 막는다 — 로그인이 없으면 401 `unauthenticated`, 스코프가 없으면 403 과
 * 보안 기록. 요청 주체는 [principalOf] 가 낸다(스코프를 채운 주체).
 */
class RequireScopeInterceptor(private val perm: Perm, private val principalOf: (HttpServletRequest) -> Principal?) : HandlerInterceptor {
    override fun preHandle(request: HttpServletRequest, response: HttpServletResponse, handler: Any): Boolean {
        val method = handler as? HandlerMethod ?: return true
        val required = method.getMethodAnnotation(RequireScope::class.java) ?: method.beanType.getAnnotation(RequireScope::class.java) ?: return true
        perm.require(requirePrincipal(principalOf(request)), required.value)
        return true
    }
}
