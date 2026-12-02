package kr.co.sandcorp.kit.spring

import jakarta.persistence.EntityManagerFactory
import jakarta.servlet.http.HttpServletRequest
import kr.co.sandcorp.kit.audit.AuditContexts
import kr.co.sandcorp.kit.audit.AuditRecorder
import kr.co.sandcorp.kit.auth.BearerBoundary
import kr.co.sandcorp.kit.auth.TokenIdentity
import kr.co.sandcorp.kit.core.errors.ErrorBoundary
import kr.co.sandcorp.kit.core.errors.KitConfigError
import kr.co.sandcorp.kit.core.ids.Ulid
import kr.co.sandcorp.kit.core.listing.CursorSigner
import kr.co.sandcorp.kit.core.listing.HmacCursorSigner
import kr.co.sandcorp.kit.core.listing.Secret
import kr.co.sandcorp.kit.mcp.CallAudit
import kr.co.sandcorp.kit.mcp.ConfirmTokens
import kr.co.sandcorp.kit.mcp.MAX_BODY
import kr.co.sandcorp.kit.mcp.McpEndpoint
import kr.co.sandcorp.kit.mcp.McpHttpRequest
import kr.co.sandcorp.kit.mcp.McpServer
import kr.co.sandcorp.kit.mcp.McpSettings
import kr.co.sandcorp.kit.mcp.McpTools
import kr.co.sandcorp.kit.mcp.PrincipalResolver
import kr.co.sandcorp.kit.mcp.ProposalQueue
import kr.co.sandcorp.kit.mcp.ToolRegistry
import org.slf4j.LoggerFactory
import org.springframework.beans.factory.ObjectProvider
import org.springframework.boot.autoconfigure.AutoConfiguration
import org.springframework.boot.autoconfigure.condition.ConditionalOnMissingBean
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty
import org.springframework.boot.autoconfigure.condition.ConditionalOnWebApplication
import org.springframework.boot.context.properties.ConfigurationProperties
import org.springframework.boot.context.properties.EnableConfigurationProperties
import org.springframework.context.annotation.Bean
import org.springframework.http.MediaType
import org.springframework.http.ResponseEntity
import org.springframework.jdbc.core.JdbcTemplate
import org.springframework.transaction.PlatformTransactionManager
import org.springframework.web.bind.annotation.RequestMapping
import org.springframework.web.bind.annotation.RestController
import java.net.URI
import kotlin.reflect.full.findAnnotation
import kotlin.reflect.full.memberProperties

/** `sandcorp.kit.mcp.*` — MCP 서버 설정(`spec/modules/mcp.md` 「설정」). `resource` 가 있어야 켜진다. */
@ConfigurationProperties("sandcorp.kit.mcp")
class KitMcpProperties {
    var resource: String = ""
    var allowedOrigins: List<String> = emptyList()
    var serverName: String = "sandcorp-kit"
    var serverVersion: String = "0.1.0"
    var instructions: String = ""
    var auditArgs: Map<String, List<String>>? = null
    var auditReadTools: String = "all"
    var list: String = "visible"
    var path: String = "/mcp"

    /** 확인 토큰·cursor 서명 비밀 — 없으면 auth 의 `server-secret`. */
    var serverSecret: String = ""

    fun toSettings() = McpSettings(resource, allowedOrigins, serverName, serverVersion, instructions, auditArgs, auditReadTools, list, path)
}

/** MCP 조립 — 도구는 앱의 [McpTools] 빈이 낸다. 주체 해석기·호출 감사 대체·승인 큐는 있으면 쓴다. */
@AutoConfiguration(after = [KitAutoConfiguration::class, KitAuthAutoConfiguration::class])
@ConditionalOnProperty(prefix = "sandcorp.kit.mcp", name = ["resource"])
@EnableConfigurationProperties(KitMcpProperties::class)
class KitMcpAutoConfiguration {
    private val log = LoggerFactory.getLogger(KitMcpAutoConfiguration::class.java)

    @Bean
    @ConditionalOnMissingBean
    fun mcpSettings(props: KitMcpProperties): McpSettings {
        val settings = props.toSettings()
        val errors = settings.errors()
        if (errors.isNotEmpty()) throw KitConfigError("MCP 설정 오류: " + errors.joinToString("; "))
        val prefix = URI.create(settings.resource).path.trimEnd('/')
        if (settings.path != prefix && !settings.path.startsWith("$prefix/")) {
            log.warn("kit_mcp.W003 MCP 엔드포인트 {} 가 RESOURCE 경로({}) 밖이라 Bearer aud 가 맞지 않아 요청이 모두 401 이다", settings.path, prefix)
        }
        return settings
    }

    @Bean
    @ConditionalOnMissingBean
    fun mcpRegistry(tools: ObjectProvider<McpTools>): ToolRegistry = ToolRegistry(tools.orderedStream().toList())

    @Bean
    @ConditionalOnMissingBean
    fun cursorSigner(props: KitMcpProperties, auth: ObjectProvider<KitAuthProperties>): CursorSigner = HmacCursorSigner(secretOf(props, auth))

    @Bean
    @ConditionalOnMissingBean
    fun confirmTokens(jdbc: JdbcTemplate, tx: PlatformTransactionManager, props: KitMcpProperties, auth: ObjectProvider<KitAuthProperties>, recorder: AuditRecorder): ConfirmTokens =
        ConfirmTokens(jdbc, tx, secretOf(props, auth), recorder)

    @Bean
    @ConditionalOnMissingBean
    fun mcpServer(
        registry: ToolRegistry,
        settings: McpSettings,
        confirm: ConfirmTokens,
        recorder: AuditRecorder,
        errors: ErrorBoundary,
        callAudit: ObjectProvider<CallAudit>,
        proposals: ObjectProvider<ProposalQueue>,
        emf: EntityManagerFactory,
    ): McpServer {
        val secrets by lazy { secretNames(emf) }
        return McpServer(registry, { settings }, confirm, recorder, errors, { callAudit.ifAvailable }, proposals.ifAvailable, secretNames = { secrets })
    }

    @Bean
    @ConditionalOnMissingBean
    fun mcpEndpoint(
        server: McpServer,
        settings: McpSettings,
        errors: ErrorBoundary,
        recorder: AuditRecorder,
        boundary: ObjectProvider<BearerBoundary>,
        resolver: ObjectProvider<PrincipalResolver>,
    ): McpEndpoint = McpEndpoint(server, { settings }, errors, recorder, boundary.ifAvailable, { resolver.ifAvailable })

    private fun secretOf(props: KitMcpProperties, auth: ObjectProvider<KitAuthProperties>): String =
        props.serverSecret.ifEmpty { auth.ifAvailable?.serverSecret.orEmpty() }.ifEmpty { throw KitConfigError("sandcorp.kit.mcp.server-secret (또는 auth 의 server-secret)가 없다") }

    /** 감사 인자에서 가릴 이름 — `password` 와 `@Secret` 이 붙은 엔티티 속성. */
    private fun secretNames(emf: EntityManagerFactory): Set<String> {
        val names = mutableSetOf("password")
        for (entity in emf.metamodel.entities) {
            val type = entity.javaType?.kotlin ?: continue
            runCatching { type.memberProperties.filter { it.findAnnotation<Secret>() != null }.forEach { names += it.name } }
        }
        return names
    }
}

@AutoConfiguration(after = [KitMcpAutoConfiguration::class], before = [KitWebAutoConfiguration::class])
@ConditionalOnProperty(prefix = "sandcorp.kit.mcp", name = ["resource"])
@ConditionalOnWebApplication(type = ConditionalOnWebApplication.Type.SERVLET)
class KitMcpWebAutoConfiguration {
    @Bean
    fun kitMcpController(endpoint: McpEndpoint): KitMcpController = KitMcpController(endpoint)
}

/** MCP Streamable HTTP 엔드포인트 — 경로는 `sandcorp.kit.mcp.path`(기본 `/mcp`). 모든 메서드를 받아 405 도 키트가 낸다. */
@CsrfExempt("Bearer 토큰(또는 앱의 주체 해석기)이 자격이고 Origin 을 검사한다")
@RestController
@RequestMapping("\${sandcorp.kit.mcp.path:/mcp}")
class KitMcpController(private val endpoint: McpEndpoint) {
    @RequestMapping
    fun serve(request: HttpServletRequest): ResponseEntity<String> {
        val body = if (request.method == "POST") request.inputStream.readNBytes(MAX_BODY + 1) else ByteArray(0)
        val answer = endpoint.serve(
            McpHttpRequest(
                method = request.method,
                origin = request.getHeader("Origin"),
                contentLength = request.contentLengthLong.takeIf { it >= 0 },
                versionHeader = request.getHeader("MCP-Protocol-Version"),
                body = body,
                identity = request.getAttribute(TOKEN_IDENTITY_ATTR) as? TokenIdentity,
                authorization = request.getHeader("Authorization"),
                path = requestPath(request),
                principal = request.kitPrincipal(),
                requestId = AuditContexts.current()?.requestId ?: Ulid.next(),
                ip = request.remoteAddr.orEmpty(),
                raw = request,
            ),
        )
        val response = ResponseEntity.status(answer.status)
        answer.headers.forEach { (name, value) -> response.header(name, value) }
        if (answer.body != null) response.contentType(MediaType.APPLICATION_JSON)
        return response.body(answer.body)
    }
}
