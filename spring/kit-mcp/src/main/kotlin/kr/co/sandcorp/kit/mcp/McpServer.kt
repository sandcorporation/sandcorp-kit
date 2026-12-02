package kr.co.sandcorp.kit.mcp

import kr.co.sandcorp.kit.audit.AuditRecorder
import kr.co.sandcorp.kit.audit.AuditResult
import kr.co.sandcorp.kit.core.errors.ErrorBoundary
import kr.co.sandcorp.kit.core.errors.KitConfigError
import kr.co.sandcorp.kit.core.errors.KitException
import kr.co.sandcorp.kit.core.errors.kitCause
import kr.co.sandcorp.kit.core.scopes.Scopes
import org.slf4j.LoggerFactory
import java.util.concurrent.ThreadLocalRandom

const val LATEST_VERSION = "2025-11-25"
val SUPPORTED_VERSIONS = listOf(LATEST_VERSION, "2025-06-18", "2025-03-26")

/** `MCP-Protocol-Version` 헤더가 없으면 이 판으로 본다(2025-06-18 규격 「Protocol Version Header」). */
const val ASSUMED_VERSION = "2025-03-26"

/** JSON-RPC 배치를 받는 판(2025-06-18 부터 배치가 빠졌다). */
val BATCH_VERSIONS = setOf("2025-03-26")

const val PARSE_ERROR = -32700
const val INVALID_REQUEST = -32600
const val METHOD_NOT_FOUND = -32601
const val INVALID_PARAMS = -32602
const val INTERNAL_ERROR = -32603
const val FORBIDDEN = -32003
const val MASK = "***"

typealias Message = Map<String, Any?>

/** 스코프 밖 도구 호출 — 단일 요청이면 전송이 HTTP 403 + `insufficient_scope`, 배치 안이면 [response] 가 그 자리의 오류다. */
class ScopeChallenge(val scope: String, val response: Message) : RuntimeException(scope, null, false, false)

/** 한 HTTP 요청의 호출 문맥. */
class Session(val context: ToolContext, val version: String)

fun kindOf(message: Any?): String {
    if (message !is Map<*, *> || message["jsonrpc"] != "2.0") return "invalid"
    val hasId = message.containsKey("id")
    if (hasId && message["id"].let { it !is String && it !is Int && it !is Long }) return "invalid"
    if (message.containsKey("method")) {
        if (message["method"] !is String) return "invalid"
        return if (hasId) "request" else "notification"
    }
    return if (hasId && (message.containsKey("result") || message.containsKey("error"))) "response" else "invalid"
}

fun rpcError(id: Any?, code: Int, text: String, data: Any? = null): Message {
    val body = linkedMapOf<String, Any?>("code" to code, "message" to text)
    if (data != null) body["data"] = data
    return linkedMapOf("jsonrpc" to "2.0", "id" to id, "error" to body)
}

private fun rpcResult(id: Any?, result: Map<String, Any?>): Message = linkedMapOf("jsonrpc" to "2.0", "id" to id, "result" to result)

/**
 * JSON-RPC 메시지 처리(spec/modules/mcp.md 「프로토콜」) — HTTP 와 무관하다. 도구 호출마다 감사 1건(출처 `mcp`)을 업무 트랜잭션 밖에 쓰고,
 * 스코프 거부는 보안 기록만 남긴다. 인자는 검사를 지난 값만 감사로 간다(`secret` 이름은 `***`, 검사에 떨어진 호출은 값 전부 `***`).
 */
class McpServer(
    private val tools: ToolRegistry,
    private val settings: () -> McpSettings,
    private val confirm: ConfirmTokens,
    private val recorder: AuditRecorder,
    private val errors: ErrorBoundary,
    private val callAudit: () -> CallAudit? = { null },
    private val proposals: ProposalQueue? = null,
    private val resultSerializer: ((Any?) -> Any?)? = null,
    private val secretNames: () -> Set<String> = { setOf("password") },
    private val random: () -> Double = { ThreadLocalRandom.current().nextDouble() },
) {
    private val log = LoggerFactory.getLogger(McpServer::class.java)

    /** 요청 하나에 대한 응답. 알림·응답이면 `null`. */
    fun handle(message: Any?, session: Session): Message? {
        when (kindOf(message)) {
            "invalid" -> return rpcError(null, INVALID_REQUEST, "Invalid Request")
            "request" -> Unit
            else -> return null
        }
        @Suppress("UNCHECKED_CAST")
        val request = message as Map<String, Any?>
        val id = request["id"]
        val params = if (request.containsKey("params")) request["params"] else emptyMap<String, Any?>()
        if (params !is Map<*, *>) return rpcError(id, INVALID_PARAMS, "params must be an object")
        @Suppress("UNCHECKED_CAST")
        params as Map<String, Any?>
        return when (val method = request["method"] as String) {
            "initialize" -> rpcResult(id, initialize(params))
            "ping" -> rpcResult(id, emptyMap())
            "tools/list" -> rpcResult(id, mapOf("tools" to listed(session.context.principal.scopes).map { it.describe() }))
            "tools/call" -> call(id, params, session)
            else -> rpcError(id, METHOD_NOT_FOUND, "Method not found: $method")
        }
    }

    /** `tools/list` 에 보일 도구 — `LIST`. 틀린 값은 가장 좁게(`visible`) 닫고 운영 알림. */
    private fun listed(scopes: Set<String>): List<Tool> = when (settings().list) {
        LIST_ALL -> tools.all()
        LIST_VISIBLE -> tools.visible(scopes)
        else -> {
            errors.configFailure("mcp-list", KitConfigError("MCP list 는 'visible' 또는 'all' 이어야 한다"))
            tools.visible(scopes)
        }
    }

    private fun initialize(params: Map<String, Any?>): Map<String, Any?> {
        val asked = params["protocolVersion"]
        val version = if (asked is String && asked in SUPPORTED_VERSIONS) asked else LATEST_VERSION
        val config = settings()
        val result = linkedMapOf<String, Any?>(
            "protocolVersion" to version,
            "capabilities" to mapOf("tools" to mapOf("listChanged" to false)),
            "serverInfo" to mapOf("name" to config.serverName, "version" to config.serverVersion),
        )
        if (config.instructions.isNotEmpty()) result["instructions"] = config.instructions
        return result
    }

    private fun invalidArgs(id: Any?, fields: Map<String, List<String>>): Message =
        rpcError(id, INVALID_PARAMS, "invalid_args", mapOf("error" to "invalid_args", "fields" to fields))

    private fun call(id: Any?, params: Map<String, Any?>, session: Session): Message {
        val name = params["name"]
        val arguments = if (params.containsKey("arguments")) params["arguments"] else emptyMap<String, Any?>()
        if (name !is String || arguments !is Map<*, *>) return rpcError(id, INVALID_PARAMS, "name and arguments are required")
        val entry = tools.find(name) ?: return rpcError(id, INVALID_PARAMS, "Unknown tool: $name", mapOf("error" to "unknown_tool"))
        // 감사 설정은 여기서 한 번 읽는다 — 핸들러 전에, 쓰기가 실행된 뒤 설정 오류로 감사를 잃지 않게.
        val policy = auditPolicy()
        val started = System.nanoTime()
        @Suppress("UNCHECKED_CAST")
        val raw = LinkedHashMap(arguments as Map<String, Any?>)
        val token = if (entry.confirm != Confirm.NONE) raw.remove(CONFIRM_ARG) else null
        var parsed: ToolArgs? = null
        var bad: Map<String, List<String>>? = null
        try {
            parsed = entry.parse(raw)
        } catch (failure: InvalidToolArgs) {
            bad = failure.fields
        }
        if (token != null && token !is String) {
            parsed = null
            bad = mapOf(CONFIRM_ARG to listOf("invalid_args"))
        }
        val appToken = if (entry.confirm == Confirm.APP) token as? String else null
        // 호출마다 새 `state`(배치의 다른 호출과 나누지 않는다) — 처리기·미리보기·제안·훅이 같이 본다.
        val context = session.context.forCall(appToken)
        @Suppress("UNCHECKED_CAST")
        val shown: Map<String, Any?> = if (parsed != null) Json.plain(parsed.values) as Map<String, Any?> else emptyMap()
        val view: Map<String, Any?> = if (parsed != null) auditedArgs(entry, shown, policy) else raw.keys.associateWith { MASK }
        val record = Call(entry, context, view, started, policy, stage(entry, token))
        record.begin() // 스코프 검사보다 먼저 — 거부된 호출도 `finish` 를 받는다
        val principal = context.principal
        if (!Scopes.has(principal.scopes, entry.scope)) {
            recorder.recordSecurity(entry.scope, "scope", meta = mapOf("tool" to name, "via" to "mcp", "outcome" to "denied"))
            record.end("denied", "insufficient_scope", kitRow = false) // 거부는 보안 기록만(키트 감사 행 없음)
            throw ScopeChallenge(
                entry.scope,
                rpcError(id, FORBIDDEN, "insufficient_scope", mapOf("error" to "insufficient_scope", "scope" to entry.scope)),
            )
        }
        if (record.beginFailed) { // 호출 감사를 시작하지 못했다 — 도구를 실행하지 않는다
            record.fallback("audit_failed", "call_audit_failed", hook = "begin_failed")
            return rpcError(id, INTERNAL_ERROR, "Internal error")
        }
        if (parsed == null) {
            record.end("invalid_args", "invalid_args")
            return invalidArgs(id, bad!!)
        }
        val value: Any?
        val outcome: String
        // 도구를 트랜잭션으로 감싸지 않는다 — 쓰기의 원자성은 업무 서비스 함수가 정한다.
        try {
            if (entry.humanApproval) { // 실행하지 않고 승인 큐로
                value = propose(entry, principal, parsed)
                outcome = "pending_approval"
            } else if (entry.confirm == Confirm.KIT && token == null) {
                value = askConfirm(entry, context, parsed, shown)
                outcome = "confirm_issued"
            } else {
                if (entry.confirm == Confirm.KIT) { // 토큰은 실행 전에 쓴다 — 실행이 실패해도 다시 쓰지 못한다
                    try {
                        confirm.redeem(token as String, entry.name, principal, digest(parsed))
                    } catch (failure: ConfirmRejected) {
                        confirm.recordRejection(entry.name, failure)
                        throw failure
                    }
                }
                value = entry.handler(context, parsed)
                outcome = "ok"
            }
        } catch (failure: Exception) {
            return failed(id, record, failure, name)
        }
        record.end(outcome, null)
        return rpcResult(id, toolResult(value))
    }

    private fun failed(id: Any?, record: Call, failure: Exception, name: String): Message {
        val kit = failure.kitCause()
        if (kit != null) { // 객체 규칙 거부(InsufficientScope)의 보안 기록은 이미 남았다
            record.end(kit.audit, kit.code)
            return rpcResult(id, kitFailure(kit))
        }
        if (failure is KitConfigError) { // 설정 오류 — 내용을 지우고 운영 로그·알림
            errors.configFailure("mcp-tool", failure)
        } else {
            log.error("MCP 도구 {} 실패", name, failure)
        }
        record.end("tool_error", "internal_error")
        return rpcResult(id, internalError())
    }

    private fun stage(entry: Tool, token: Any?): String = when {
        entry.humanApproval -> CallStages.PROPOSE
        entry.confirm == Confirm.KIT && token == null -> CallStages.PREVIEW
        else -> CallStages.CALL
    }

    private fun propose(entry: Tool, principal: kr.co.sandcorp.kit.core.tenancy.Principal, parsed: ToolArgs): Map<String, Any?> {
        val queue = proposals ?: throw KitConfigError("MCP 도구 ${entry.name}: 사람 승인 도구는 승인 큐(ProposalQueue)가 있어야 한다")
        @Suppress("UNCHECKED_CAST")
        val id = queue.propose(principal, entry.action, Json.plain(parsed.values) as Map<String, Any?>)
        return linkedMapOf("status" to "pending_approval", "proposal_id" to id)
    }

    /** 확인 토큰을 묶을 인자 해시 — 보낸 값이 아니라 검사를 지난 값(기본값 포함). */
    private fun digest(parsed: ToolArgs): String = Json.sha256(Json.canonical(parsed.values))

    private fun askConfirm(entry: Tool, context: ToolContext, parsed: ToolArgs, shown: Map<String, Any?>): Map<String, Any?> {
        val preview = entry.preview?.invoke(context, parsed) ?: LinkedHashMap(shown)
        val (token, expires) = confirm.issue(entry.name, context.principal, digest(parsed))
        return linkedMapOf(
            "status" to "confirm_required", "preview" to preview, CONFIRM_ARG to token, "expires_at" to expires.toString(),
            "next" to "같은 인자에 $CONFIRM_ARG 를 실어 다시 부르면 실행한다",
        )
    }

    private fun toolResult(raw: Any?): Map<String, Any?> {
        val value = resultSerializer?.invoke(raw) ?: raw
        val text = Json.write(value)
        val result = linkedMapOf<String, Any?>("content" to listOf(mapOf("type" to "text", "text" to text)), "isError" to false)
        if (value is Map<*, *>) result["structuredContent"] = Json.MAPPER.readValue(text, Any::class.java)
        return result
    }

    /** 키트 오류의 `isError` 결과 — 갈래 오류 코드·메시지·`fields`. */
    private fun kitFailure(error: KitException): Map<String, Any?> {
        val body = errors.body(error.code, error.message.orEmpty(), error.fields, error.extra)
        return linkedMapOf("content" to listOf(mapOf("type" to "text", "text" to error.message.orEmpty())), "structuredContent" to body, "isError" to true)
    }

    /** 버그·설정 오류의 `isError` 결과 — 내용 없이 `internal_error` 만. */
    private fun internalError(): Map<String, Any?> {
        val text = "도구 실행 중 오류가 났다"
        return linkedMapOf("content" to listOf(mapOf("type" to "text", "text" to text)), "structuredContent" to errors.body("internal_error", text), "isError" to true)
    }

    // --- 감사 ---

    private class Policy(val limits: Map<String, List<String>>?, val readRatio: Double, val callAudit: CallAudit?)

    private fun auditPolicy(): Policy {
        val config = settings()
        val ratio = config.readRatio() ?: run {
            errors.configFailure("mcp-tool", KitConfigError("MCP audit-read-tools 가 틀렸다 — 읽기 도구 호출을 전부 남긴다"))
            1.0
        }
        val hook = try {
            callAudit()
        } catch (failure: KitConfigError) {
            errors.configFailure("mcp-call-audit", failure)
            null
        }
        return Policy(config.auditArgs, ratio, hook)
    }

    /** 감사로 가는 인자 — 도구(없으면 `*`)의 항목이 있으면 목록의 키만 값을 남기고 나머지는 `{"len": n}`. 항목이 없으면 전체(`secret` 가림만). */
    private fun auditedArgs(entry: Tool, args: Map<String, Any?>, policy: Policy): Map<String, Any?> {
        val keep = policy.limits?.let { it[entry.name] ?: it[AUDIT_ALL_ARGS] }
        val limited = if (keep == null) args else args.mapValues { (key, value) -> if (key in keep) value else mapOf("len" to sizeOf(value)) }
        @Suppress("UNCHECKED_CAST")
        return redact(limited) as Map<String, Any?>
    }

    /** 문자열 길이, 목록·사전 크기. 크기를 잴 수 없는 값(수·불리언·null)은 0 — 값을 안 새긴다. */
    private fun sizeOf(value: Any?): Int = when (value) {
        is String -> value.length
        is Collection<*> -> value.size
        is Map<*, *> -> value.size
        else -> 0
    }

    private fun redact(value: Any?): Any? = when (value) {
        is Map<*, *> -> secretNames().let { names -> value.entries.associate { (k, v) -> k.toString() to if (k in names) MASK else redact(v) } }
        is List<*> -> value.map(::redact)
        else -> value
    }

    private fun hookFailed(phase: String, failure: Exception) {
        errors.configFailure("mcp-call-audit", KitConfigError("MCP CALL_AUDIT.$phase 가 ${failure.javaClass.simpleName} 로 실패했다", failure))
    }

    /** 호출 하나의 감사 — `CALL_AUDIT` 의 `begin`·`finish`, 없으면 키트 감사 행. 호출 지점은 [end] 하나라 어느 길도 같은 규칙을 탄다. */
    private inner class Call(val entry: Tool, val context: ToolContext, val view: Map<String, Any?>, val started: Long, val policy: Policy, val stage: String) {
        private var handle: Any? = null
        private var begun = false
        var beginFailed = false
            private set

        fun begin() {
            val auditor = policy.callAudit ?: return
            try {
                handle = auditor.begin(entry, context, copyOf(view), stage)
                begun = true
            } catch (failure: Exception) {
                beginFailed = true
                hookFailed("begin", failure)
            }
        }

        /** 호출의 끝. [kitRow] 가 거짓(스코프 거부)이면 키트 감사 행을 만들지 않는다 — 보안 기록만. */
        fun end(outcome: String, code: String?, kitRow: Boolean = true) {
            val auditor = policy.callAudit
            if (auditor == null) {
                if (kitRow) fallback(outcome, code)
                return
            }
            if (!begun) return // `begin` 이 실패한 호출 — `finish` 짝이 없다
            try {
                auditor.finish(handle, context, outcome, code)
            } catch (failure: Exception) { // 응답은 그대로 — 대신 키트 감사 행이 남아 호출이 빠지지 않는다
                hookFailed("finish", failure)
                if (kitRow) fallback(outcome, code, hook = "finish_failed")
            }
        }

        /** 키트 감사 행(`mcp.tool.called`). 대체 훅이 실패했을 때 [hook] 에 까닭을 남긴다. */
        fun fallback(outcome: String, code: String?, hook: String? = null) {
            // 훅 실패로 대신 남기는 행은 샘플링하지 않는다 — 빠지면 호출이 어디에도 안 남는다.
            if (hook == null && outcome == "ok" && entry.readOnly && !sampled(policy.readRatio)) return
            val meta = linkedMapOf<String, Any?>("tool" to entry.name, "args" to view, "outcome" to outcome, "ms" to (System.nanoTime() - started) / 1_000_000)
            if (code != null) meta["error"] = code
            if (hook != null) meta["call_audit"] = hook
            recorder.recordChange("mcp.tool.called", "kit_mcp.tool", entry.name, meta = meta, result = if (outcome == "ok") AuditResult.OK else AuditResult.ERROR)
        }
    }

    private fun sampled(ratio: Double): Boolean = when {
        ratio >= 1 -> true
        ratio <= 0 -> false
        else -> random() < ratio
    }

    private fun copyOf(view: Map<String, Any?>): Map<String, Any?> = LinkedHashMap<String, Any?>().also { copy -> view.forEach { (k, v) -> copy[k] = deepCopy(v) } }

    private fun deepCopy(value: Any?): Any? = when (value) {
        is Map<*, *> -> LinkedHashMap<String, Any?>().also { copy -> value.forEach { (k, v) -> copy[k.toString()] = deepCopy(v) } }
        is List<*> -> value.map(::deepCopy)
        else -> value
    }
}
