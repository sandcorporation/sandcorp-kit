package kr.co.sandcorp.kit.mcp

import kr.co.sandcorp.kit.audit.AuditContext
import kr.co.sandcorp.kit.audit.AuditContexts
import kr.co.sandcorp.kit.audit.AuditRecorder
import kr.co.sandcorp.kit.auth.BearerBoundary
import kr.co.sandcorp.kit.auth.TokenIdentity
import kr.co.sandcorp.kit.auth.wwwAuthenticate
import kr.co.sandcorp.kit.core.clock.KitClock
import kr.co.sandcorp.kit.core.errors.ErrorBoundary
import kr.co.sandcorp.kit.core.errors.KitConfigError
import kr.co.sandcorp.kit.core.errors.KitException
import kr.co.sandcorp.kit.core.errors.TenantForbidden
import kr.co.sandcorp.kit.core.errors.Unauthenticated
import kr.co.sandcorp.kit.core.tenancy.Principal
import kr.co.sandcorp.kit.core.tenancy.TenantRuntime
import kr.co.sandcorp.kit.core.tenancy.Via

/** 서블릿을 모르는 요청 — 컨트롤러가 채운다. [body] 는 최대 [MAX_BODY]+1 바이트만 읽은 것. */
class McpHttpRequest(
    val method: String,
    val origin: String?,
    val contentLength: Long?,
    val versionHeader: String?,
    val body: ByteArray,
    /** Bearer 경계가 검증한 토큰의 주인(없으면 `null`). */
    val identity: TokenIdentity?,
    /** 요청 필터가 정한 주체(없으면 `null`). */
    val principal: Principal?,
    val requestId: String,
    val ip: String = "",
    /** 원 요청(서블릿이면 `HttpServletRequest`) — 주체 해석기·도구 문맥으로 간다. */
    val raw: Any? = null,
    /** `Authorization` 머리 원문 — 거절 사유 훅이 「없음/보호 경로 밖/검증 안 됨」을 가른다. */
    val authorization: String? = null,
    val path: String = "",
)

class McpHttpResponse(val status: Int, val body: String? = null, val headers: Map<String, String> = emptyMap())

/**
 * Streamable HTTP 한 엔드포인트(spec/modules/mcp.md 「전송」). POST 한 번에 JSON 한 답 — SSE·세션 ID 없음.
 * 검사 순서: 메서드(405) → `Origin`(403) → 본문 크기(413) → `MCP-Protocol-Version`(400) → 주체(401) → JSON(400) → 배치 규칙(400) → 메시지(200·202·403).
 */
class McpEndpoint(
    private val server: McpServer,
    private val settings: () -> McpSettings,
    private val errors: ErrorBoundary,
    private val recorder: AuditRecorder,
    private val boundary: BearerBoundary?,
    private val resolver: () -> PrincipalResolver? = { null },
    /** `Authorization` 머리 원문 — 거절 사유 훅이 「없음/보호 경로 밖/검증 안 됨」을 가른다. */
    val authorization: String? = null,
    val path: String = "",
) {
    fun serve(request: McpHttpRequest): McpHttpResponse {
        if (request.method != "POST") return McpHttpResponse(405, headers = mapOf("Allow" to "POST"))
        val config = settings()
        val origin = request.origin
        if (origin != null && origin !in config.allowedOrigins) {
            recorder.recordSecurity("mcp.origin", "origin", meta = mapOf("origin" to origin.take(200)))
            return json(403, errors.body("origin_forbidden", "허용되지 않은 Origin"))
        }
        if ((request.contentLength ?: 0) > MAX_BODY || request.body.size > MAX_BODY) return McpHttpResponse(413)
        val version = request.versionHeader?.takeIf { it.isNotEmpty() } ?: ASSUMED_VERSION
        if (version !in SUPPORTED_VERSIONS) return badRequest("Unsupported MCP-Protocol-Version")
        val (principal, access) = when (val found = principalOf(request, config)) {
            is Found.Reply -> return found.answer
            is Found.Who -> found.principal to found.access
        }
        val payload = try {
            Json.read(request.body)
        } catch (_: Exception) {
            return badRequest("Parse error", PARSE_ERROR)
        }
        val context = ToolContext(principal, TenantRuntime.currentOrNull(), KitClock.clock(), request.requestId, access, request.raw)
        val session = Session(context, version)
        return AuditContexts.with(AuditContext(request.requestId, request.ip, { principal })) {
            if (payload is List<*>) batch(payload, session, config) else single(payload, session, config)
        }
    }

    private sealed interface Found {
        class Who(val principal: Principal, val access: Any?) : Found

        class Reply(val answer: McpHttpResponse) : Found
    }

    private fun reply(error: KitException): Found = Found.Reply(answer(error))

    private fun answer(error: KitException): McpHttpResponse {
        val answered = errors.httpAnswer(error)
        return json(answered.status, answered.body, answered.headers)
    }

    private fun principalOf(request: McpHttpRequest, config: McpSettings): Found {
        val resolve = try {
            resolver()
        } catch (failure: KitConfigError) {
            return configAnswer(failure)
        }
        if (resolve != null) return resolved(resolve, request)
        val identity = request.identity
        if (identity == null) {
            boundary?.announce(if (request.authorization.isNullOrBlank()) "missing" else if (!boundary.applies(request.path)) "outside_protected_paths" else "unverified")
            return Found.Reply(json(401, errors.body("unauthenticated", "Bearer 토큰이 필요하다"), mapOf("WWW-Authenticate" to wwwAuthenticate(config.resource))))
        }
        if (identity.access.claims["aud"] != config.resource) { // 다른 자원용 토큰(토큰 전달 금지)
            val rejected = boundary?.reject("audience", config.resource) ?: kr.co.sandcorp.kit.auth.InvalidToken("토큰을 받을 수 없다", config.resource)
            return reply(rejected)
        }
        val principal = request.principal ?: return reply(Unauthenticated("로그인이 필요하다"))
        return Found.Who(principal.copy(via = Via.MCP), identity.access)
    }

    /**
     * `PRINCIPAL_RESOLVER` 가 주체를 정한다 — 토큰 읽기·`aud` 검사는 건너뛴다. 주체가 아닌 값을 주거나 예외를 던지면 키트 Bearer 경로로 되돌아가지
     * 않고 닫는다(500 `internal_error`, 내용 없음). 주체에 `tenantId` 가 있는데 요청 테넌트 문맥이 없거나 다르면 403 `tenant_forbidden`.
     */
    private fun resolved(resolve: PrincipalResolver, request: McpHttpRequest): Found {
        val principal = try {
            resolve.resolve(request.raw)
        } catch (failure: KitException) {
            return reply(failure)
        } catch (failure: Exception) { // 예외 문장은 남기지 않는다(요청의 자격 증명이 섞일 수 있다) — 클래스 이름만
            return configAnswer(KitConfigError("MCP 주체 해석기가 ${failure.javaClass.simpleName} 로 실패했다"))
        }
        if (principal.tenantId != null && TenantRuntime.currentOrNull()?.id != principal.tenantId) {
            return reply(TenantForbidden("주체의 테넌트가 요청 테넌트와 다르다"))
        }
        return Found.Who(principal.copy(via = Via.MCP), null)
    }

    private fun configAnswer(failure: KitConfigError): Found.Reply {
        val answered = errors.httpConfigAnswer(failure)
        return Found.Reply(json(answered.status, answered.body, answered.headers))
    }

    private fun single(payload: Any?, session: Session, config: McpSettings): McpHttpResponse {
        if (kindOf(payload) == "invalid") return badRequest("Invalid Request")
        if (kindOf(payload) != "request") return McpHttpResponse(202)
        return try {
            json(200, server.handle(payload, session))
        } catch (challenge: ScopeChallenge) {
            json(
                403, challenge.response,
                mapOf("WWW-Authenticate" to "Bearer error=\"insufficient_scope\", scope=\"${challenge.scope}\", " + wwwAuthenticate(config.resource).removePrefix("Bearer ")),
            )
        }
    }

    private fun batch(payload: List<Any?>, session: Session, config: McpSettings): McpHttpResponse {
        if (session.version !in BATCH_VERSIONS) return badRequest("JSON-RPC batch is not supported in ${session.version}")
        if (payload.isEmpty()) return badRequest("Empty batch")
        if (payload.any { kindOf(it) == "request" && (it as Map<*, *>)["method"] == "initialize" }) return badRequest("initialize cannot be batched")
        val responses = payload.mapNotNull { item ->
            try {
                server.handle(item, session)
            } catch (challenge: ScopeChallenge) {
                challenge.response
            }
        }
        return if (responses.isEmpty()) McpHttpResponse(202) else json(200, responses)
    }

    private fun badRequest(text: String, code: Int = INVALID_REQUEST) = json(400, rpcError(null, code, text))

    private fun json(status: Int, body: Any?, headers: Map<String, String> = emptyMap()) = McpHttpResponse(status, Json.write(body), headers)
}
