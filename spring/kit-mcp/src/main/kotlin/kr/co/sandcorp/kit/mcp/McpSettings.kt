package kr.co.sandcorp.kit.mcp

import kr.co.sandcorp.kit.core.tenancy.Principal

const val LIST_VISIBLE = "visible"
const val LIST_ALL = "all"
const val AUDIT_ALL_ARGS = "*"
const val MAX_BODY = 1024 * 1024

/** MCP 설정(`spec/modules/mcp.md` 「설정」) — 호출 때마다 읽는다(`() -> McpSettings`). */
data class McpSettings(
    /** 정규 URI — 토큰 `aud` 가 정확히 이것. 인가 서버의 resources 에도 넣는다. */
    val resource: String = "",
    val allowedOrigins: List<String> = emptyList(),
    val serverName: String = "sandcorp-kit",
    val serverVersion: String = "0.1.0",
    val instructions: String = "",
    /** 도구 이름(또는 `*`) → 감사에 값을 남길 인자 키. `null` 이면 전체. */
    val auditArgs: Map<String, List<String>>? = null,
    /** `all`(기본)·`off`·0~1 의 수(글자). */
    val auditReadTools: String = "all",
    /** `visible`(기본)·`all`. */
    val list: String = LIST_VISIBLE,
    /** 엔드포인트 경로 — `resource` 의 경로 접두 안이어야 한다. */
    val path: String = "/mcp",
) {
    /** 틀린 값(시스템 검사 `kit_mcp.E001`·`E002`·`E004` 에 해당) — 시작 때 막는다. */
    fun errors(): List<String> = buildList {
        if (!resource.startsWith("https://") && !resource.startsWith("http://")) add("sandcorp.kit.mcp.resource 가 없다")
        if (list != LIST_VISIBLE && list != LIST_ALL) add("sandcorp.kit.mcp.list 는 'visible' 또는 'all' 이어야 한다")
        if (readRatio() == null) add("sandcorp.kit.mcp.audit-read-tools 는 'all'·'off'·0 과 1 사이의 수여야 한다")
        auditArgs?.forEach { (tool, keys) -> if (tool.isEmpty() || keys.any { it.isEmpty() }) add("audit-args[$tool] 는 도구 이름과 인자 키가 비면 안 된다") }
    }

    /** 감사 읽기 도구 비율. 틀린 값이면 `null`. */
    fun readRatio(): Double? = when (auditReadTools) {
        "all" -> 1.0
        "off" -> 0.0
        else -> auditReadTools.toDoubleOrNull()?.takeIf { it in 0.0..1.0 }
    }
}

/** 앱이 자기 인증을 이미 끝낸 요청에서 주체를 만드는 길(`PRINCIPAL_RESOLVER`) — 동기이고 DB 를 보지 않는다. */
fun interface PrincipalResolver {
    fun resolve(request: Any?): Principal
}

/** 호출 감사 대체(`CALL_AUDIT`) — 키트의 `mcp.tool.called` 행 대신 `begin`·`finish` 한 쌍. */
interface CallAudit {
    /** 도구를 찾은 직후, 인자 검사·스코프 검사보다 먼저. [arguments] 는 감사 인자 제한을 거친 사본. */
    fun begin(entry: Tool, context: ToolContext, arguments: Map<String, Any?>, stage: String): Any?

    /** 호출의 모든 끝에서 한 번. [handle] 은 [begin] 이 돌려준 값(`null` 이어도 불린다). */
    fun finish(handle: Any?, context: ToolContext, outcome: String, code: String?)
}

object CallStages {
    const val CALL = "call"
    const val PREVIEW = "preview"
    const val PROPOSE = "propose"
    val ALL = setOf(CALL, PREVIEW, PROPOSE)
}
