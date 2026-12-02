package kr.co.sandcorp.kit.spring

import jakarta.servlet.DispatcherType
import jakarta.servlet.FilterChain
import jakarta.servlet.http.HttpServletRequest
import jakarta.servlet.http.HttpServletResponse
import kr.co.sandcorp.kit.auth.AccessTokenValidator
import kr.co.sandcorp.kit.auth.AmbiguousCredentials
import kr.co.sandcorp.kit.auth.AuthGate
import kr.co.sandcorp.kit.auth.AuthSecrets
import kr.co.sandcorp.kit.auth.AuthSession
import kr.co.sandcorp.kit.auth.BearerRejectedHook
import kr.co.sandcorp.kit.auth.AuthSettings
import kr.co.sandcorp.kit.auth.AuthTenant
import kr.co.sandcorp.kit.auth.AuthorizeOutcome
import kr.co.sandcorp.kit.auth.BearerBoundary
import kr.co.sandcorp.kit.auth.CimdFetcher
import kr.co.sandcorp.kit.auth.Clients
import kr.co.sandcorp.kit.auth.Federation
import kr.co.sandcorp.kit.auth.Grants
import kr.co.sandcorp.kit.auth.JwksCaches
import kr.co.sandcorp.kit.auth.LoginStep
import kr.co.sandcorp.kit.auth.OAuthError
import kr.co.sandcorp.kit.auth.OAuthServer
import kr.co.sandcorp.kit.auth.ProviderConfig
import kr.co.sandcorp.kit.auth.ResetMailer
import kr.co.sandcorp.kit.auth.SessionLogin
import kr.co.sandcorp.kit.auth.SigningKeys
import kr.co.sandcorp.kit.auth.Social
import kr.co.sandcorp.kit.auth.SocialProfile
import kr.co.sandcorp.kit.auth.TokenOutcome
import kr.co.sandcorp.kit.auth.TrustedIssuer
import kr.co.sandcorp.kit.auth.UserDirectory
import kr.co.sandcorp.kit.auth.WELL_KNOWN_RESOURCE
import kr.co.sandcorp.kit.core.errors.InvalidArgs
import kr.co.sandcorp.kit.core.errors.NoTenantContext
import kr.co.sandcorp.kit.core.errors.NotFound
import kr.co.sandcorp.kit.core.errors.NotPermitted
import kr.co.sandcorp.kit.core.errors.Unauthenticated
import kr.co.sandcorp.kit.core.outbound.Credential
import kr.co.sandcorp.kit.core.outbound.Limits
import kr.co.sandcorp.kit.core.outbound.Target
import kr.co.sandcorp.kit.core.outbound.Transmitter
import kr.co.sandcorp.kit.core.tenancy.TenantRuntime
import org.springframework.beans.factory.ObjectProvider
import org.springframework.beans.factory.annotation.Qualifier
import org.springframework.boot.autoconfigure.AutoConfiguration
import org.springframework.boot.autoconfigure.condition.ConditionalOnMissingBean
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty
import org.springframework.boot.autoconfigure.condition.ConditionalOnWebApplication
import org.springframework.boot.context.properties.ConfigurationProperties
import org.springframework.boot.context.properties.EnableConfigurationProperties
import org.springframework.boot.web.servlet.FilterRegistrationBean
import org.springframework.context.annotation.Bean
import org.springframework.core.Ordered
import org.springframework.http.HttpHeaders
import org.springframework.http.MediaType
import org.springframework.http.ResponseEntity
import org.springframework.jdbc.core.JdbcTemplate
import org.springframework.security.crypto.factory.PasswordEncoderFactories
import org.springframework.transaction.support.TransactionTemplate
import org.springframework.web.bind.annotation.DeleteMapping
import org.springframework.web.bind.annotation.GetMapping
import org.springframework.web.bind.annotation.PathVariable
import org.springframework.web.bind.annotation.PostMapping
import org.springframework.web.bind.annotation.RequestBody
import org.springframework.web.bind.annotation.RequestMapping
import org.springframework.web.bind.annotation.RequestMethod
import org.springframework.web.bind.annotation.RequestParam
import org.springframework.web.bind.annotation.RestController
import org.springframework.web.filter.OncePerRequestFilter
import org.springframework.web.method.HandlerMethod
import org.springframework.web.servlet.HandlerInterceptor
import org.springframework.web.servlet.config.annotation.InterceptorRegistry
import org.springframework.web.servlet.config.annotation.WebMvcConfigurer
import org.springframework.web.util.UrlPathHelper
import org.springframework.core.annotation.AnnotatedElementUtils
import org.springframework.web.servlet.HandlerExceptionResolver
import java.net.URLEncoder
import java.security.MessageDigest
import java.security.SecureRandom
import java.util.Base64

/** `sandcorp.kit.auth.*` — 인증 설정(`spec/modules/auth.md` 「설정」). `server-secret` 이 있어야 auth 가 켜진다. */
@ConfigurationProperties("sandcorp.kit.auth")
class KitAuthProperties {
    var modes: Set<String> = setOf(AuthSettings.SESSION)
    var issuer: String = ""
    var resources: List<String> = emptyList()
    var scopes: List<String> = emptyList()
    var trustedIssuers: List<TrustedIssuerProps> = emptyList()
    var protectedPaths: List<String> = emptyList()
    var cimd: Boolean = false
    var cimdScopes: List<String> = emptyList()
    var cimdMaxClients: Int = 1000
    var cimdAllow: List<String>? = null
    var lockFailures: Int = 5
    var lockWindow: Long = 900
    var recentAuth: Long = 600
    var totpPendingTtl: Long = 300
    var resetTtl: Long = 1800
    var loginIdInAudit: String = "raw"
    var totpIssuer: String = ""
    var resetUrl: String = ""
    var loginUrl: String = "/kit/auth/login/"

    /** 리프레시 회전 직후 재전송 유예(초, 0~300). 0 이면 유예 없음. */
    var refreshReuseGrace: Long = 0

    /** 해시·서명에 쓰는 서버 비밀(환경 변수로 준다). */
    var serverSecret: String = ""

    /** 서명 개인키·TOTP 비밀을 DB 에 암호화해 두는 비밀 문자열(환경 변수로 준다). */
    var keyEncryptionKey: String? = null
    var providers: Map<String, ProviderProps> = emptyMap()

    class TrustedIssuerProps {
        var iss: String = ""
        var jwksUri: String = ""
        var audience: String = ""
        var tenantClaim: String = "tenant"
        var algorithms: List<String> = listOf("EdDSA", "RS256")
        var typs: List<String> = listOf("at+jwt")
        var checkNbf: Boolean = true
        var scopeMap: Map<String, List<String>> = emptyMap()
    }

    class ProviderProps {
        var clientId: String = ""
        var clientSecret: String = ""
        var redirectUri: String = ""
    }

    fun toSettings() = AuthSettings(
        modes, issuer, resources, scopes,
        trustedIssuers.map { TrustedIssuer(it.iss, it.jwksUri, it.audience, it.tenantClaim, it.algorithms, it.typs, it.checkNbf, it.scopeMap) },
        protectedPaths, cimd, cimdScopes, cimdMaxClients, cimdAllow, lockFailures, lockWindow, recentAuth, totpPendingTtl, resetTtl, loginIdInAudit, totpIssuer, resetUrl, loginUrl, refreshReuseGrace,
    )
}

/** 첫 소셜 로그인 가입 정책(`ON_FIRST_SOCIAL_LOGIN`) — 사용자 id 를 돌려주거나 null(거부). */
fun interface SocialFirstLogin {
    fun userFor(profile: SocialProfile): String?
}

/** 첫 연합 로그인 가입 정책(`ON_FIRST_FEDERATED_LOGIN`) — **멱등**이어야 한다. */
fun interface FederatedFirstLogin {
    fun userFor(access: kr.co.sandcorp.kit.auth.AccessToken): String?
}

/** 거절 사유 훅(`ON_BEARER_REJECTED`) — 401 을 내기 직전에 한 번 부른다. 로그·계측용이라 응답을 바꾸지 못한다. */
fun interface BearerRejectedListener {
    fun rejected(request: HttpServletRequest, reason: String)
}

/** 브라우저 세션 한 칸을 `HttpSession` 으로. */
class HttpAuthSession(private val request: HttpServletRequest) : AuthSession {
    override fun get(key: String): Any? = request.getSession(false)?.getAttribute(key)

    override fun set(key: String, value: Any?) = request.getSession(true).setAttribute(key, value)

    override fun remove(key: String): Any? {
        val session = request.getSession(false) ?: return null
        return session.getAttribute(key).also { session.removeAttribute(key) }
    }

    override val userId: String? get() = get(USER) as? String

    override fun signIn(userId: String) {
        if (request.getSession(false) != null) request.changeSessionId() else request.getSession(true)
        set(USER, userId)
    }

    override fun signOut() {
        request.getSession(false)?.invalidate()
    }

    companion object {
        const val USER = "kit.auth.user"
    }
}

/** [kr.co.sandcorp.kit.spring.OutboundGate] 를 auth 의 [AuthGate] 로. */
class OutboundAuthGate(private val gate: OutboundGate) : AuthGate {
    override fun public(limits: Limits): Transmitter = gate.public(limits)

    override fun configured(name: String, origins: Collection<String>, limits: Limits, credentials: List<Credential>, bearerTo: Collection<Target>): Transmitter =
        gate.configured(name, origins, limits, credentials, bearerTo)
}

/** auth 조립(`sandcorp.kit.auth.server-secret` 이 있을 때). 사용자 표는 앱의 [UserDirectory] 빈이 넣는다. */
@AutoConfiguration(after = [KitAutoConfiguration::class], before = [KitWebAutoConfiguration::class])
@ConditionalOnProperty(prefix = "sandcorp.kit.auth", name = ["server-secret"])
@EnableConfigurationProperties(KitAuthProperties::class)
class KitAuthAutoConfiguration {
    @Bean
    @ConditionalOnMissingBean
    fun authSettings(props: KitAuthProperties): AuthSettings = props.toSettings()

    @Bean
    @ConditionalOnMissingBean(AuthGate::class)
    fun authGate(gate: OutboundGate): AuthGate = OutboundAuthGate(gate)

    @Bean
    @ConditionalOnMissingBean
    fun authSecrets(props: KitAuthProperties): AuthSecrets = AuthSecrets(props.serverSecret, props.keyEncryptionKey)

    @Bean
    @ConditionalOnMissingBean
    fun signingKeys(jdbc: JdbcTemplate, tx: TransactionTemplate, secrets: AuthSecrets): SigningKeys = SigningKeys(jdbc, tx, secrets)

    @Bean
    @ConditionalOnMissingBean
    fun authGrants(jdbc: JdbcTemplate, tx: TransactionTemplate): Grants = Grants(jdbc, tx)

    @Bean
    @ConditionalOnMissingBean
    fun authClients(jdbc: JdbcTemplate, tx: TransactionTemplate, settings: AuthSettings, gate: AuthGate, grants: Grants): Clients =
        Clients(jdbc, tx, { settings }, PasswordEncoderFactories.createDelegatingPasswordEncoder(), { if (settings.cimd) CimdFetcher(gate.public(Limits.METADATA)) else null }, grants)

    @Bean
    @ConditionalOnMissingBean
    fun oauthServer(
        jdbc: JdbcTemplate, tx: TransactionTemplate, secrets: AuthSecrets, keys: SigningKeys, grants: Grants, clients: Clients, settings: AuthSettings, users: UserDirectory,
    ): OAuthServer = OAuthServer(jdbc, tx, secrets, keys, grants, clients, { settings }, users)

    @Bean
    @ConditionalOnMissingBean
    fun accessTokenValidator(settings: AuthSettings, server: OAuthServer, gate: AuthGate): AccessTokenValidator =
        AccessTokenValidator({ settings.trustedIssuers + listOfNotNull(server.localIssuer()) }, gate, listOf(server.gvCheck))

    @Bean
    @ConditionalOnMissingBean
    fun sessionLogin(
        jdbc: JdbcTemplate, tx: TransactionTemplate, secrets: AuthSecrets, users: UserDirectory, settings: AuthSettings, mailer: ObjectProvider<ResetMailer>,
    ): SessionLogin = SessionLogin(jdbc, tx, secrets, users, { settings }, mailer.getIfAvailable { ResetMailer { _, _, _ -> } })

    @Bean
    @ConditionalOnMissingBean
    fun social(
        jdbc: JdbcTemplate, tx: TransactionTemplate, gate: AuthGate, login: SessionLogin, users: UserDirectory, props: KitAuthProperties, first: ObjectProvider<SocialFirstLogin>,
    ): Social = Social(
        jdbc, tx, gate, JwksCaches(gate), login, users,
        { props.providers.mapValues { ProviderConfig(it.value.clientId, it.value.clientSecret, it.value.redirectUri) } },
        first.ifAvailable?.let { hook -> { profile: SocialProfile -> hook.userFor(profile) } },
    )

    @Bean
    @ConditionalOnMissingBean
    fun federation(jdbc: JdbcTemplate, tx: TransactionTemplate, users: UserDirectory, first: ObjectProvider<FederatedFirstLogin>): Federation =
        Federation(jdbc, tx, users, first.ifAvailable?.let { hook -> { access: kr.co.sandcorp.kit.auth.AccessToken -> hook.userFor(access) } })

    @Bean
    @ConditionalOnMissingBean
    fun bearerBoundary(settings: AuthSettings, validator: AccessTokenValidator, server: OAuthServer, federation: Federation, users: UserDirectory, listener: ObjectProvider<BearerRejectedListener>): BearerBoundary =
        BearerBoundary({ settings }, validator, { settings.trustedIssuers + listOfNotNull(server.localIssuer()) }, server, federation, users).also { boundary ->
            // 앱이 `BearerRejectedListener` 빈을 내면 401 직전에 (요청, 사유)를 받는다 — 응답은 바뀌지 않는다.
            listener.ifAvailable?.let { hook ->
                boundary.onRejected = BearerRejectedHook { reason ->
                    val request = (org.springframework.web.context.request.RequestContextHolder.getRequestAttributes() as? org.springframework.web.context.request.ServletRequestAttributes)?.request
                    if (request != null) hook.rejected(request, reason)
                }
            }
        }

    /** 로그인 사용자 = 세션에 둔 사용자(없는·비활성 사용자나 비밀번호가 바뀌어 옛 표지를 든 세션은 끝낸다) — 앱이 따로 [KitSessionUser] 를 내면 그쪽이 이긴다. */
    @Bean
    @ConditionalOnMissingBean
    fun kitSessionUser(login: SessionLogin): KitSessionUser = KitSessionUser { login.sessionUser(HttpAuthSession(it))?.id }
}

/** auth HTTP — 필터·컨트롤러(서블릿 웹 한정). */
@AutoConfiguration(after = [KitAuthAutoConfiguration::class], before = [KitWebAutoConfiguration::class])
@ConditionalOnProperty(prefix = "sandcorp.kit.auth", name = ["server-secret"])
@ConditionalOnWebApplication(type = ConditionalOnWebApplication.Type.SERVLET)
class KitAuthWebAutoConfiguration {
    /** Bearer 경계(`HIGHEST_PRECEDENCE + 5`) → 요청 필터(`+ 10`). CSRF 는 핸들러 앞의 [KitCsrfInterceptor] 한 곳에서 건다. */
    @Bean
    fun kitBearerFilter(boundary: BearerBoundary, @Qualifier("handlerExceptionResolver") resolver: HandlerExceptionResolver): FilterRegistrationBean<KitBearerFilter> =
        FilterRegistrationBean(KitBearerFilter(boundary, resolver)).also { it.order = Ordered.HIGHEST_PRECEDENCE + 5 }

    /** 세션 쓰기의 CSRF 확인 — 매핑된 모든 핸들러가 이 한 곳을 지난다(면제는 [CsrfExempt] 로 밝힌 핸들러뿐). */
    @Bean
    fun kitCsrf(boundary: BearerBoundary): WebMvcConfigurer = object : WebMvcConfigurer {
        override fun addInterceptors(registry: InterceptorRegistry) {
            registry.addInterceptor(KitCsrfInterceptor(boundary)).order(Ordered.HIGHEST_PRECEDENCE)
        }
    }

    @Bean
    fun kitAuthController(login: SessionLogin, social: Social, settings: AuthSettings): KitAuthController = KitAuthController(login, social, settings)

    @Bean
    fun kitOAuthController(server: OAuthServer, boundary: BearerBoundary, login: SessionLogin, settings: AuthSettings, jdbc: JdbcTemplate): KitOAuthController =
        KitOAuthController(server, boundary, login, settings, jdbc)
}

/**
 * CSRF 면제 표지 — 세션 쿠키를 읽지 않거나 다른 방식으로 인증하는 핸들러에만 단다([reason] 에 까닭). 표지가 없는 핸들러의 쓰기(POST·PUT·PATCH·DELETE)는
 * 모두 쿠키 `csrftoken` ↔ 헤더 `X-CSRFToken` 이 같아야 한다.
 */
@kotlin.annotation.Target(AnnotationTarget.FUNCTION, AnnotationTarget.CLASS)
@kotlin.annotation.Retention(AnnotationRetention.RUNTIME)
annotation class CsrfExempt(val reason: String)

/** 앱 안의 요청 경로(컨텍스트 경로·`;` 매개변수를 뺀다) — Bearer 경계·CSRF 가 같은 경로로 판정한다. */
internal fun requestPath(request: HttpServletRequest): String = UrlPathHelper.defaultInstance.getPathWithinApplication(request)

/** 세션 쓰기의 CSRF 확인(쿠키 `csrftoken` ↔ 헤더 `X-CSRFToken`). 면제: [CsrfExempt] 핸들러, 그리고 [BearerBoundary.bearerFor] 가 Bearer 로 보는 요청(쿠키를 읽지 않는다). */
class KitCsrfInterceptor(private val boundary: BearerBoundary) : HandlerInterceptor {
    private class CsrfFailed : NotPermitted("CSRF 토큰이 없거나 틀렸다") {
        override val defaultCode: String get() = "csrf_failed"
        override val security: Boolean get() = true
    }

    override fun preHandle(request: HttpServletRequest, response: HttpServletResponse, handler: Any): Boolean {
        if (request.dispatcherType != DispatcherType.REQUEST || request.method !in UNSAFE) return true
        if (handler is HandlerMethod && exempt(handler)) return true
        if (boundary.bearerFor(requestPath(request), request.getHeader("Authorization")) != null) return true
        val cookie = request.cookies?.firstOrNull { it.name == COOKIE }?.value.orEmpty()
        val header = request.getHeader(HEADER).orEmpty()
        if (cookie.isEmpty() || !MessageDigest.isEqual(cookie.toByteArray(), header.toByteArray())) throw CsrfFailed()
        return true
    }

    companion object {
        const val COOKIE = "csrftoken"
        const val HEADER = "X-CSRFToken"
        private val UNSAFE = setOf("POST", "PUT", "PATCH", "DELETE")

        fun exempt(handler: HandlerMethod): Boolean =
            handler.getMethodAnnotation(CsrfExempt::class.java) != null || AnnotatedElementUtils.findMergedAnnotation(handler.beanType, CsrfExempt::class.java) != null
    }
}

/** `Authorization: Bearer` → 토큰 검증 → 주인을 요청 속성에(필터 [KitRequestFilter] 가 주체로 바꾼다). 보호 경로 밖의 Bearer 는 읽지 않는다. */
class KitBearerFilter(private val boundary: BearerBoundary, private val resolver: HandlerExceptionResolver) : OncePerRequestFilter() {
    override fun doFilterInternal(request: HttpServletRequest, response: HttpServletResponse, chain: FilterChain) {
        val path = requestPath(request)
        val token = boundary.bearerFor(path, request.getHeader("Authorization"))
        if (token != null) {
            try {
                if (request.cookies?.any { it.name == "JSESSIONID" } == true) throw AmbiguousCredentials("세션과 Bearer 를 함께 보낼 수 없다")
                val identity = boundary.authenticate(token, path)
                request.setAttribute(TOKEN_IDENTITY_ATTR, identity)
                identity.access.tenant?.let { request.setAttribute(TOKEN_CLAIMS_ATTR, mapOf("tenant" to it)) }
            } catch (error: kr.co.sandcorp.kit.core.errors.KitException) {
                resolver.resolveException(request, response, null, error)
                return
            }
        }
        chain.doFilter(request, response)
    }
}

private val RANDOM = SecureRandom()

private fun body(raw: Map<String, Any?>?, required: Set<String>, optional: Set<String> = emptySet()): Map<String, String> {
    val body = raw ?: emptyMap()
    val fields = linkedMapOf<String, List<String>>()
    for (key in body.keys - required - optional) fields[key] = listOf("not_allowed")
    for (key in required) if ((body[key] as? String).isNullOrEmpty()) fields[key] = listOf("required")
    for (key in optional) if (key in body && body[key] !is String) fields[key] = listOf("invalid")
    if (fields.isNotEmpty()) throw InvalidArgs("요청 본문이 틀렸다", fields = fields)
    return body.mapValues { it.value as String }
}

private fun noContent(): ResponseEntity<Void> = ResponseEntity.noContent().build()

/** 세션 로그인·소셜 HTTP(`spec/openapi/auth.yaml`) — `/kit/auth/`. `MODES` 에 `session` 이 없으면 404. */
@RestController
@RequestMapping("/kit/auth")
class KitAuthController(private val login: SessionLogin, private val social: Social, private val settings: AuthSettings) {
    private fun session(request: HttpServletRequest): HttpAuthSession {
        if (!settings.session) throw NotFound("세션 로그인이 꺼져 있다")
        return HttpAuthSession(request)
    }

    private fun signedIn(request: HttpServletRequest) = session(request).also { login.signedInUser(it) }

    @GetMapping("/csrf/", "/csrf")
    fun csrf(request: HttpServletRequest, response: HttpServletResponse): ResponseEntity<Void> {
        session(request)
        if (request.cookies?.none { it.name == KitCsrfInterceptor.COOKIE } != false) {
            val token = Base64.getUrlEncoder().withoutPadding().encodeToString(ByteArray(32).also(RANDOM::nextBytes))
            response.addHeader(HttpHeaders.SET_COOKIE, "${KitCsrfInterceptor.COOKIE}=$token; Path=/; SameSite=Lax" + if (request.isSecure) "; Secure" else "")
        }
        return noContent()
    }

    @PostMapping("/login/", "/login")
    fun login(@RequestBody raw: Map<String, Any?>?, request: HttpServletRequest): Map<String, Any?> {
        val body = body(raw, setOf("username", "password"))
        return mapOf("status" to login.loginPassword(session(request), body.getValue("username"), body.getValue("password")).wire)
    }

    @PostMapping("/login/totp/", "/login/totp")
    fun loginTotp(@RequestBody raw: Map<String, Any?>?, request: HttpServletRequest): Map<String, Any?> {
        login.loginTotp(session(request), body(raw, setOf("code")).getValue("code"))
        return mapOf("status" to "ok")
    }

    @PostMapping("/logout/", "/logout")
    fun logout(request: HttpServletRequest): ResponseEntity<Void> {
        login.logout(session(request))
        return noContent()
    }

    @GetMapping("/session/", "/session")
    fun current(request: HttpServletRequest): Map<String, Any?> {
        val session = session(request)
        val user = login.signedInUser(session)
        return linkedMapOf("user" to user.id, "display" to user.username, "recent_auth" to login.hasRecentAuth(session), "totp" to login.hasTotp(user.id))
    }

    @PostMapping("/reauth/", "/reauth")
    fun reauth(@RequestBody raw: Map<String, Any?>?, request: HttpServletRequest): ResponseEntity<Void> {
        val session = signedIn(request)
        val body = body(raw, setOf("password"), setOf("code"))
        login.reauthenticate(session, body.getValue("password"), body["code"])
        return noContent()
    }

    @PostMapping("/password/", "/password")
    fun password(@RequestBody raw: Map<String, Any?>?, request: HttpServletRequest): ResponseEntity<Void> {
        login.changePassword(signedIn(request), body(raw, setOf("password")).getValue("password"))
        return noContent()
    }

    @PostMapping("/password/reset/", "/password/reset")
    fun passwordReset(@RequestBody raw: Map<String, Any?>?, request: HttpServletRequest): ResponseEntity<Map<String, Any?>> {
        session(request)
        login.requestPasswordReset(body(raw, setOf("email")).getValue("email"))
        return ResponseEntity.status(202).body(mapOf("status" to "sent"))
    }

    @PostMapping("/password/reset/confirm/", "/password/reset/confirm")
    fun passwordResetConfirm(@RequestBody raw: Map<String, Any?>?, request: HttpServletRequest): ResponseEntity<Void> {
        session(request)
        val body = body(raw, setOf("token", "password"))
        login.confirmPasswordReset(body.getValue("token"), body.getValue("password"))
        return noContent()
    }

    @PostMapping("/totp/", "/totp")
    fun totpSetup(request: HttpServletRequest): ResponseEntity<Map<String, Any?>> {
        val setup = login.totpSetup(signedIn(request))
        return ResponseEntity.status(201).body(mapOf("secret" to setup.secret, "uri" to setup.uri))
    }

    @DeleteMapping("/totp/", "/totp")
    fun totpDisable(request: HttpServletRequest): ResponseEntity<Void> {
        login.totpDisable(signedIn(request))
        return noContent()
    }

    @PostMapping("/totp/confirm/", "/totp/confirm")
    fun totpConfirm(@RequestBody raw: Map<String, Any?>?, request: HttpServletRequest): ResponseEntity<Void> {
        login.totpConfirm(signedIn(request), body(raw, setOf("code")).getValue("code"))
        return noContent()
    }

    private fun base(request: HttpServletRequest): String {
        val port = request.serverPort
        val standard = (request.scheme == "https" && port == 443) || (request.scheme == "http" && port == 80)
        return "${request.scheme}://${request.serverName}${if (standard) "" else ":$port"}"
    }

    @GetMapping("/social/{provider}/start/", "/social/{provider}/start")
    fun socialStart(
        @PathVariable provider: String, @RequestParam(defaultValue = "login") intent: String, @RequestParam(defaultValue = "") next: String, request: HttpServletRequest,
    ): ResponseEntity<Void> {
        val session = session(request)
        if (intent != "login" && intent != "link") throw InvalidArgs("intent 는 login 또는 link", fields = mapOf("intent" to listOf("invalid")))
        val safe = if (next.startsWith("/") && !next.startsWith("//") && !next.startsWith("/\\")) next else ""
        val url = social.start(session, provider, intent, safe, base(request))
        return ResponseEntity.status(302).header(HttpHeaders.LOCATION, url).build()
    }

    @GetMapping("/social/{provider}/callback/", "/social/{provider}/callback")
    fun socialCallback(@PathVariable provider: String, @RequestParam query: Map<String, String>, request: HttpServletRequest): ResponseEntity<Map<String, Any?>> {
        val session = session(request)
        val result = social.finish(session, provider, query, base(request))
        val status = if (result.intent == "link") {
            social.link(session, result.profile)
            "linked"
        } else {
            social.signIn(session, result.profile).wire
        }
        if (result.nextUrl.isNotEmpty() && status != LoginStep.TOTP_REQUIRED.wire) return ResponseEntity.status(302).header(HttpHeaders.LOCATION, result.nextUrl).build()
        return ResponseEntity.ok(mapOf("status" to status, "provider" to provider))
    }

    @GetMapping("/social/identities/", "/social/identities")
    fun socialIdentities(request: HttpServletRequest): Map<String, Any?> {
        val session = session(request)
        val user = login.signedInUser(session)
        return mapOf(
            "items" to social.identitiesOf(user.id).map {
                linkedMapOf("id" to it.id, "provider" to it.provider, "email" to it.email, "display_name" to it.displayName, "linked_at" to it.linkedAt?.toInstant()?.toString())
            },
        )
    }

    @DeleteMapping("/social/identities/{id}/", "/social/identities/{id}")
    fun socialUnlink(@PathVariable id: Long, request: HttpServletRequest): ResponseEntity<Void> {
        social.unlink(session(request), id)
        return noContent()
    }
}

/** 인가 서버·자원 서버 HTTP — oauth 아래와 well-known 아래의 끝점. `MODES` 에 `authorization_server` 가 없으면 인가 끝점은 404. */
@RestController
class KitOAuthController(
    private val server: OAuthServer,
    private val boundary: BearerBoundary,
    private val login: SessionLogin,
    private val settings: AuthSettings,
    private val jdbc: JdbcTemplate,
) {
    private fun enabled() {
        if (!settings.authorizationServer) throw NotFound("인가 서버가 꺼져 있다")
    }

    private fun params(request: HttpServletRequest): Map<String, List<String>> = request.parameterMap.mapValues { it.value.toList() }

    private fun basic(request: HttpServletRequest): Pair<String, String>? {
        val header = request.getHeader("Authorization") ?: return null
        if (!header.startsWith("Basic ", ignoreCase = true)) return null
        val decoded = try {
            String(Base64.getDecoder().decode(header.substring(6).trim()), Charsets.UTF_8)
        } catch (_: IllegalArgumentException) {
            return null
        }
        val id = decoded.substringBefore(':', "")
        return if (':' !in decoded) null else java.net.URLDecoder.decode(id, Charsets.UTF_8) to java.net.URLDecoder.decode(decoded.substringAfter(':'), Charsets.UTF_8)
    }

    private fun tenantFor(userId: String): AuthTenant {
        TenantRuntime.currentOrNull()?.let { return AuthTenant(it.id, it.slug) }
        val rows = jdbc.query(
            "SELECT t.id, t.slug FROM kit_core_membership m JOIN kit_core_tenant t ON t.id = m.tenant_id WHERE m.user_id = ? AND m.status = 'active' AND t.status = 'active'",
            { rs, _ -> AuthTenant(rs.getString(1), rs.getString(2)) }, userId,
        )
        return rows.singleOrNull() ?: throw NoTenantContext("테넌트를 정할 수 없다")
    }

    private fun oauthError(error: OAuthError): ResponseEntity<Map<String, Any?>> =
        ResponseEntity.status(error.status).header(HttpHeaders.CACHE_CONTROL, "no-store").contentType(MediaType.APPLICATION_JSON).body(error.body())

    @RequestMapping("/oauth/authorize", method = [RequestMethod.GET, RequestMethod.POST])
    fun authorize(request: HttpServletRequest): ResponseEntity<Any> {
        enabled()
        val session = HttpAuthSession(request)
        val userId = login.sessionUser(session)?.id
        if (userId == null) {
            val here = request.requestURI + (request.queryString?.let { "?$it" } ?: "")
            return ResponseEntity.status(302).header(HttpHeaders.LOCATION, settings.loginUrl + "?next=" + URLEncoder.encode(here, Charsets.UTF_8)).build()
        }
        val tenant = tenantFor(userId)
        val decision = if (request.method == "POST") request.getParameter("decision")?.let { it == "allow" } else null
        val authTime = (session[SessionLogin.AUTH_AT] as? Double)?.toLong() ?: kr.co.sandcorp.kit.core.clock.KitClock.now().epochSecond
        return when (val outcome = server.authorize(params(request), userId, tenant, authTime, decision)) {
            is AuthorizeOutcome.Redirect -> ResponseEntity.status(302).header(HttpHeaders.LOCATION, outcome.location).build()
            is AuthorizeOutcome.Rejected -> ResponseEntity.status(outcome.status).body(mapOf("error" to outcome.error, "error_description" to outcome.description))
            is AuthorizeOutcome.NeedsConsent -> ResponseEntity.ok(
                linkedMapOf(
                    "consent_required" to true,
                    "client" to linkedMapOf("client_id" to outcome.client.clientId, "name" to outcome.client.name),
                    "scopes" to outcome.scopes, "tenant" to tenant.slug,
                ),
            )
        }
    }

    @CsrfExempt("클라이언트 인증(코드·PKCE·클라이언트 비밀)이 자격이고 세션 쿠키를 읽지 않는다")
    @PostMapping("/oauth/token")
    fun token(request: HttpServletRequest): ResponseEntity<Map<String, Any?>> {
        enabled()
        return when (val outcome = server.token(params(request), basic(request))) {
            is TokenOutcome.Issued -> ResponseEntity.ok().header(HttpHeaders.CACHE_CONTROL, "no-store").header(HttpHeaders.PRAGMA, "no-cache").body(outcome.body)
            is TokenOutcome.Failed -> oauthError(outcome.error)
        }
    }

    @CsrfExempt("클라이언트 인증이 자격이고 세션 쿠키를 읽지 않는다")
    @PostMapping("/oauth/revoke")
    fun revoke(request: HttpServletRequest): ResponseEntity<Map<String, Any?>> {
        enabled()
        return try {
            server.revokeToken(params(request), basic(request))
            ResponseEntity.ok().build()
        } catch (error: OAuthError) {
            oauthError(error)
        }
    }

    @CsrfExempt("Bearer 토큰만 읽고 세션 쿠키를 읽지 않는다")
    @RequestMapping("/oauth/userinfo", method = [RequestMethod.GET, RequestMethod.POST])
    fun userinfo(request: HttpServletRequest): Map<String, Any?> {
        enabled()
        val token = BearerBoundary.bearerToken(request.getHeader("Authorization")) ?: throw Unauthenticated("토큰이 없다")
        return boundary.userinfo(token)
    }

    @GetMapping("/oauth/jwks.json")
    fun jwks(): Map<String, Any?> {
        enabled()
        return server.keys.jwks()
    }

    @GetMapping("/.well-known/openid-configuration", "/.well-known/oauth-authorization-server")
    fun metadata(): Map<String, Any?> {
        enabled()
        return server.metadata()
    }

    @GetMapping("/oauth/consents")
    fun consents(request: HttpServletRequest): Map<String, Any?> {
        enabled()
        val user = login.signedInUser(HttpAuthSession(request))
        return mapOf(
            "items" to server.consents(user.id).map {
                linkedMapOf("id" to it.id, "client_id" to it.clientId, "client_name" to it.clientName, "tenant" to it.tenant, "scopes" to it.scopes, "granted_at" to it.grantedAt.toInstant().toString())
            },
        )
    }

    @PostMapping("/oauth/consents/{id}/revoke")
    fun consentRevoke(@PathVariable id: Long, request: HttpServletRequest): ResponseEntity<Void> {
        enabled()
        val user = login.signedInUser(HttpAuthSession(request))
        if (!server.revokeConsent(id, user.id)) throw NotFound("동의가 없다")
        return noContent()
    }

    /** RFC 9728 — 설정과 무관하게 공개다. */
    @GetMapping(WELL_KNOWN_RESOURCE, "$WELL_KNOWN_RESOURCE/**")
    fun protectedResource(request: HttpServletRequest): Map<String, Any?> =
        boundary.protectedResource(requestPath(request).removePrefix(WELL_KNOWN_RESOURCE).trim('/'))
}
