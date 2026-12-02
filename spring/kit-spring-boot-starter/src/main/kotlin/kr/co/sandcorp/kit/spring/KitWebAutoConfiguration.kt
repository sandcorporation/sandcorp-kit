package kr.co.sandcorp.kit.spring

import kr.co.sandcorp.kit.core.errors.ErrorBoundary
import kr.co.sandcorp.kit.core.errors.KitConfigError
import kr.co.sandcorp.kit.core.errors.KitException
import kr.co.sandcorp.kit.core.errors.kitCause
import org.springframework.boot.autoconfigure.AutoConfiguration
import jakarta.servlet.FilterChain
import jakarta.servlet.http.HttpServletRequest
import jakarta.servlet.http.HttpServletResponse
import kr.co.sandcorp.kit.audit.AuditContext
import kr.co.sandcorp.kit.audit.AuditContexts
import kr.co.sandcorp.kit.audit.AuditHistory
import kr.co.sandcorp.kit.core.errors.InvalidArgs
import kr.co.sandcorp.kit.core.ext.KitProperties
import kr.co.sandcorp.kit.core.ids.Ulid
import kr.co.sandcorp.kit.auth.TokenIdentity
import kr.co.sandcorp.kit.core.scopes.Scopes
import kr.co.sandcorp.kit.core.tenancy.Principal
import kr.co.sandcorp.kit.core.tenancy.PrincipalKind
import kr.co.sandcorp.kit.core.tenancy.Via
import kr.co.sandcorp.kit.core.tenancy.RequestFacts
import kr.co.sandcorp.kit.core.tenancy.TenantRuntime
import kr.co.sandcorp.kit.core.tenancy.TenantService
import kr.co.sandcorp.kit.core.tenancy.subdomainOf
import kr.co.sandcorp.kit.perm.EffectiveScopes
import kr.co.sandcorp.kit.perm.Perm
import kr.co.sandcorp.kit.perm.RequireScopeInterceptor
import kr.co.sandcorp.kit.perm.Role
import kr.co.sandcorp.kit.perm.Roles
import kr.co.sandcorp.kit.perm.requirePrincipal
import org.springframework.beans.factory.annotation.Qualifier
import org.springframework.boot.autoconfigure.condition.ConditionalOnMissingBean
import org.springframework.boot.web.servlet.FilterRegistrationBean
import org.springframework.core.Ordered
import org.springframework.web.bind.annotation.DeleteMapping
import org.springframework.web.bind.annotation.GetMapping
import org.springframework.web.bind.annotation.PatchMapping
import org.springframework.web.bind.annotation.PathVariable
import org.springframework.web.bind.annotation.PostMapping
import org.springframework.web.bind.annotation.PutMapping
import org.springframework.web.bind.annotation.RequestBody
import org.springframework.web.bind.annotation.RequestMapping
import org.springframework.web.bind.annotation.RestController
import org.springframework.web.context.request.RequestContextHolder
import org.springframework.web.context.request.ServletRequestAttributes
import org.springframework.web.filter.OncePerRequestFilter
import org.springframework.web.servlet.HandlerExceptionResolver
import org.springframework.web.servlet.config.annotation.InterceptorRegistry
import org.springframework.web.servlet.config.annotation.WebMvcConfigurer
import org.springframework.boot.autoconfigure.condition.ConditionalOnClass
import org.springframework.boot.autoconfigure.condition.ConditionalOnWebApplication
import org.springframework.context.annotation.Bean
import org.springframework.http.HttpHeaders
import org.springframework.http.ResponseEntity
import org.springframework.web.bind.annotation.ExceptionHandler
import org.springframework.web.bind.annotation.RestControllerAdvice

/** HTTP 경계 — 키트 오류는 오류 형식(`{error, message, fields, …}`)으로, 설정 오류는 500 `internal_error` 로만 답한다. */
@AutoConfiguration(after = [KitAutoConfiguration::class])
@ConditionalOnWebApplication(type = ConditionalOnWebApplication.Type.SERVLET)
@ConditionalOnClass(RestControllerAdvice::class)
class KitWebAutoConfiguration {
    @Bean
    fun kitErrorAdvice(boundary: ErrorBoundary): KitErrorAdvice = KitErrorAdvice(boundary)

    /** 보안 기록의 `meta` 에 붙는 요청 경로·메서드. */
    @Bean
    fun requestInfo(): RequestInfo = RequestInfo { (RequestContextHolder.getRequestAttributes() as? ServletRequestAttributes)?.request?.let { it.requestURI to it.method } }

    @Bean
    @ConditionalOnMissingBean
    fun kitSessionUser(): KitSessionUser = KitSessionUser { it.remoteUser }

    /** 요청마다 감사 문맥(요청 id·IP·주체) → 테넌트 문맥 → 실효 스코프를 연다. */
    @Bean
    fun kitRequestFilter(
        tenants: TenantService,
        scopes: EffectiveScopes,
        props: KitProperties,
        session: KitSessionUser,
        @Qualifier("handlerExceptionResolver") resolver: HandlerExceptionResolver,
    ): FilterRegistrationBean<KitRequestFilter> =
        FilterRegistrationBean(KitRequestFilter(tenants, scopes, props, session, resolver)).also { it.order = Ordered.HIGHEST_PRECEDENCE + 10 }

    @Bean
    fun kitAuditController(history: AuditHistory, perm: Perm): KitAuditController = KitAuditController(history, perm)

    @Bean
    fun kitPermController(roles: Roles, perm: Perm): KitPermController = KitPermController(roles, perm)

    @Bean
    fun kitRequireScope(perm: Perm): WebMvcConfigurer = object : WebMvcConfigurer {
        override fun addInterceptors(registry: InterceptorRegistry) {
            registry.addInterceptor(RequireScopeInterceptor(perm) { it.kitPrincipal() })
        }
    }
}

const val PRINCIPAL_ATTR = "kit.principal"
const val TOKEN_CLAIMS_ATTR = "kit.token.claims"

/** Bearer 경계가 토큰의 주인(`kr.co.sandcorp.kit.auth.TokenIdentity`)을 싣는 요청 속성. */
const val TOKEN_IDENTITY_ATTR = "kit.token.identity"
private val REQUEST_ID = Regex("[A-Za-z0-9._-]{1,64}")

/** 요청 주체 — [KitRequestFilter] 가 세션 사용자·멤버십·역할로 만든다(로그인이 없으면 `null`). */
fun HttpServletRequest.kitPrincipal(): Principal? = getAttribute(PRINCIPAL_ATTR) as? Principal

/** 로그인한 사용자 이름(내부 사용자 id) — 앱이 세션·헤더·JWT 어느 쪽이든 이 한 칸으로 알려 준다. */
fun interface KitSessionUser {
    fun userOf(request: HttpServletRequest): String?
}

class KitRequestFilter(
    private val tenants: TenantService,
    private val scopes: EffectiveScopes,
    private val props: KitProperties,
    private val session: KitSessionUser,
    private val resolver: HandlerExceptionResolver,
) : OncePerRequestFilter() {
    override fun doFilterInternal(request: HttpServletRequest, response: HttpServletResponse, chain: FilterChain) {
        val requestId = request.getHeader("X-Request-ID")?.takeIf { REQUEST_ID.matches(it) } ?: Ulid.next()
        response.setHeader("X-Request-ID", requestId)
        var principal: Principal? = null
        val context = AuditContext(requestId, request.remoteAddr.orEmpty(), { principal }, anonymousVia = "web")
        AuditContexts.with(context) {
            try {
                @Suppress("UNCHECKED_CAST")
                val claims = request.getAttribute(TOKEN_CLAIMS_ATTR) as? Map<String, Any?>
                val identity = request.getAttribute(TOKEN_IDENTITY_ATTR) as? TokenIdentity
                val facts = RequestFacts(
                    token = claims?.get("tenant") as? String,
                    header = request.getHeader("X-Tenant")?.trim()?.takeIf { it.isNotEmpty() },
                    subdomain = subdomainOf(request.serverName, props.tenantDomain),
                    session = identity?.userId ?: session.userOf(request),
                )
                val resolved = tenants.resolve(facts)
                val proceed = {
                    principal = tokenPrincipal(identity, resolved) ?: resolved.principal?.let(scopes::withScopes)
                    request.setAttribute(PRINCIPAL_ATTR, principal)
                    chain.doFilter(request, response)
                }
                val tenant = resolved.tenant
                if (tenant != null) TenantRuntime.with(tenant, proceed) else proceed()
            } catch (e: KitException) {
                resolver.resolveException(request, response, null, e)
            }
        }
    }

    /**
     * Bearer 토큰의 주체 — 사람은 `iss`·`sub` 그대로 `via=api`, 실효 스코프 = 토큰 스코프 ∩ 그 테넌트의 역할(멤버십이 없으면 빈 집합).
     * 클라이언트는 `kind=client`, 스코프 = 토큰 스코프 ∩ 그 테넌트의 클라이언트 역할 배정(배정이 없으면 빈 집합).
     */
    private fun tokenPrincipal(identity: TokenIdentity?, resolved: kr.co.sandcorp.kit.core.tenancy.Resolved): Principal? {
        identity ?: return null
        val access = identity.access
        val client = identity.client
        if (client != null) {
            val tenantId = resolved.tenant?.id
            val held = if (tenantId == null) emptySet() else identity.clientScopes(tenantId)
            return Principal(
                access.issuer.iss, access.sub, PrincipalKind.CLIENT, Via.API, clientId = client.clientId, tenantId = tenantId,
                scopes = Scopes.intersect(access.scopes, held), display = client.name,
            )
        }
        val base = resolved.principal ?: return null
        val delegated = base.membershipId?.let { scopes.delegated(access.scopes, it) } ?: emptySet()
        return base.copy(iss = access.issuer.iss, sub = access.sub, via = Via.API, scopes = delegated)
    }
}

/** `GET /kit/audit/<type>/<id>/` — 객체 이력 타임라인(spec/openapi/audit.yaml). 로그인 필요, `audit.read` 스코프. */
@RestController
class KitAuditController(private val history: AuditHistory, private val perm: Perm) {
    @GetMapping("/kit/audit/{type}/{id}/", "/kit/audit/{type}/{id}")
    fun timeline(@PathVariable type: String, @PathVariable id: String, request: HttpServletRequest): Map<String, Any?> {
        val principal = requirePrincipal(request.kitPrincipal())
        perm.require(principal, "audit.read")
        return mapOf("items" to history.history(type, id, principal.scopes).map { it.toMap() })
    }
}

/** `/kit/perm` 아래 — 역할 관리 HTTP(spec/openapi/perm.yaml). */
@RestController
@RequestMapping("/kit/perm")
class KitPermController(private val roles: Roles, private val perm: Perm) {
    private fun who(request: HttpServletRequest) = requirePrincipal(request.kitPrincipal())

    private fun roleJson(role: Role): Map<String, Any?> = linkedMapOf(
        "key" to role.key, "name" to role.name, "scopes" to role.scopes.sorted(), "system" to role.system, "global" to role.isGlobal,
    )

    @GetMapping("/me/", "/me")
    fun me(request: HttpServletRequest): Map<String, Any?> = who(request).let { mapOf("tenant" to it.tenantId, "scopes" to it.scopes.sorted()) }

    @GetMapping("/roles/", "/roles")
    fun list(request: HttpServletRequest): Map<String, Any?> = mapOf("items" to roles.listRoles(who(request)).map(::roleJson))

    @PostMapping("/roles/", "/roles")
    fun clone(@RequestBody body: Map<String, Any?>, request: HttpServletRequest): ResponseEntity<Map<String, Any?>> {
        val principal = who(request)
        val source = body["from"] as? String
        val key = body["key"] as? String
        if (source == null || key == null) throw InvalidArgs("from·key 가 필요하다", fields = mapOf("key" to listOf("required")))
        return ResponseEntity.status(201).body(roleJson(roles.clone(principal, source, key, body["name"])))
    }

    @PatchMapping("/roles/{key}/", "/roles/{key}")
    fun update(@PathVariable key: String, @RequestBody body: Map<String, Any?>, request: HttpServletRequest): Map<String, Any?> {
        val principal = who(request)
        val scopes = body["scopes"]
        if (scopes != null && scopes !is List<*>) throw InvalidArgs("scopes 는 배열이다", fields = mapOf("scopes" to listOf("invalid_scope")))
        return roleJson(roles.update(principal, key, scopes, body["name"]))
    }

    @PutMapping("/members/{membership}/roles/{key}/", "/members/{membership}/roles/{key}")
    fun assign(@PathVariable membership: Long, @PathVariable key: String, request: HttpServletRequest): Map<String, Any?> =
        mapOf("membership" to membership, "roles" to roles.assign(who(request), membership, key))

    @DeleteMapping("/members/{membership}/roles/{key}/", "/members/{membership}/roles/{key}")
    fun unassign(@PathVariable membership: Long, @PathVariable key: String, request: HttpServletRequest): Map<String, Any?> =
        mapOf("membership" to membership, "roles" to roles.unassign(who(request), membership, key))

    @PostMapping("/members/{membership}/disable/", "/members/{membership}/disable")
    fun disable(@PathVariable membership: Long, request: HttpServletRequest): Map<String, Any?> =
        roles.disable(who(request), membership).let { mapOf("membership" to it.id, "status" to it.status) }
}

@RestControllerAdvice
class KitErrorAdvice(private val boundary: ErrorBoundary) {
    @ExceptionHandler(KitException::class)
    fun kit(error: KitException): ResponseEntity<Map<String, Any>> = answer(boundary.httpAnswer(error))

    /** 영속 계층이 감싼 키트 오류(저장 때 테넌트 가드의 `cross_tenant_reference` 등)는 풀어서 답한다. 아니면 그대로 던진다. */
    @ExceptionHandler(org.springframework.dao.DataAccessException::class, jakarta.persistence.PersistenceException::class, org.springframework.transaction.TransactionException::class)
    fun wrapped(error: Exception): ResponseEntity<Map<String, Any>> = answer(boundary.httpAnswer(error.kitCause() ?: throw error))

    @ExceptionHandler(KitConfigError::class)
    fun config(error: KitConfigError): ResponseEntity<Map<String, Any>> = answer(boundary.httpConfigAnswer(error))

    private fun answer(answer: kr.co.sandcorp.kit.core.errors.HttpAnswer): ResponseEntity<Map<String, Any>> {
        val headers = HttpHeaders()
        answer.headers.forEach { (name, value) -> headers.add(name, value) }
        return ResponseEntity.status(answer.status).headers(headers).body(answer.body)
    }
}

/** Spring Security 가 있으면 `hasPermission(...)` 이 키트 판단(스코프 → 객체 규칙 → 테넌트)을 쓰게 한다 — ID·타입으로 묻는 호출도 JPA 로 대상을 풀어 같은 판단을 하고, 못 풀면 거부한다. */
@AutoConfiguration(after = [KitAutoConfiguration::class])
@ConditionalOnClass(org.springframework.security.access.PermissionEvaluator::class)
class KitPermissionEvaluatorAutoConfiguration {
    @Bean
    @ConditionalOnMissingBean(org.springframework.security.access.PermissionEvaluator::class)
    fun kitPermissionEvaluator(perm: Perm, em: jakarta.persistence.EntityManager): org.springframework.security.access.PermissionEvaluator =
        kr.co.sandcorp.kit.perm.KitPermissionEvaluator(perm, targets = kr.co.sandcorp.kit.perm.JpaTargetResolver(em))
}
