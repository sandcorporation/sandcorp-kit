package kr.co.sandcorp.kit.perm

import jakarta.servlet.http.HttpServletRequest
import jakarta.servlet.http.HttpServletResponse
import kr.co.sandcorp.kit.core.tenancy.Principal
import org.springframework.security.access.PermissionEvaluator
import org.springframework.security.core.Authentication
import org.springframework.web.method.HandlerMethod
import org.springframework.web.servlet.HandlerInterceptor
import java.io.Serializable

/**
 * Spring Security `PermissionEvaluator` — `hasPermission(#booking, 'booking.update')` 이 [Perm.check] 와 같은 판단을 한다
 * (스코프 → 객체 규칙 → 테넌트). 판단만 하고 기록하지 않는다. 인증 객체의 주체([Authentication.getPrincipal])가 [Principal] 이어야 한다.
 */
class KitPermissionEvaluator(private val perm: Perm, private val principalOf: (Authentication) -> Principal? = { it.principal as? Principal }) : PermissionEvaluator {
    override fun hasPermission(authentication: Authentication, targetDomainObject: Any?, permission: Any): Boolean {
        val principal = principalOf(authentication) ?: return false
        return perm.check(principal, permission as? String ?: return false, targetDomainObject) is Decision.Allowed
    }

    /** 객체를 싣지 못한 호출(`targetId`·`targetType`)은 스코프만 본다 — 객체 규칙은 객체가 있어야 걸린다. */
    override fun hasPermission(authentication: Authentication, targetId: Serializable, targetType: String, permission: Any): Boolean =
        hasPermission(authentication, null, permission)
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
