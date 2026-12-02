package kr.co.sandcorp.kit.mcp

import kr.co.sandcorp.kit.core.errors.KitConfigError
import kr.co.sandcorp.kit.core.scopes.Scopes
import kr.co.sandcorp.kit.core.tenancy.Principal
import kr.co.sandcorp.kit.core.tenancy.TenantRef
import java.math.BigDecimal
import java.time.Clock
import java.time.Instant
import java.time.LocalDate
import java.time.LocalDateTime
import java.time.LocalTime
import java.time.OffsetDateTime
import java.time.ZoneOffset
import java.util.UUID

/** 확인 토큰 인자 이름 — 인자 모델이 같은 이름을 쓰면 등록 오류. */
const val CONFIRM_ARG = "confirm_token"

private val NAME = Regex("[A-Za-z0-9_-]{1,64}")

/** 인자 값 하나가 틀렸다 — 도구 호출은 `-32602 invalid_args` 로 거절한다. */
class ArgInvalid : RuntimeException(null, null, false, false)

/** 인자 한 칸의 형. 스키마(`inputSchema` 의 JSON Schema 조각)와 값 읽기를 함께 가진다. */
sealed class ArgType {
    abstract fun schema(): Map<String, Any?>

    /** JSON 값(null 아님)을 도구가 받는 값으로. 틀리면 [ArgInvalid]. */
    abstract fun parse(raw: Any): Any

    class Text(private val min: Int? = null, private val max: Int? = null) : ArgType() {
        override fun schema(): Map<String, Any?> = linkedMapOf<String, Any?>("type" to "string").also { s ->
            min?.let { s["minLength"] = it }
            max?.let { s["maxLength"] = it }
        }

        override fun parse(raw: Any): Any {
            if (raw !is String || (min != null && raw.length < min) || (max != null && raw.length > max)) throw ArgInvalid()
            return raw
        }
    }

    class Whole(private val min: Long? = null, private val max: Long? = null) : ArgType() {
        override fun schema(): Map<String, Any?> = linkedMapOf<String, Any?>("type" to "integer").also { s ->
            min?.let { s["minimum"] = it }
            max?.let { s["maximum"] = it }
        }

        override fun parse(raw: Any): Any {
            val value = when (raw) {
                is Int -> raw.toLong()
                is Long -> raw
                else -> throw ArgInvalid()
            }
            if ((min != null && value < min) || (max != null && value > max)) throw ArgInvalid()
            return value
        }
    }

    object Real : ArgType() {
        override fun schema(): Map<String, Any?> = mapOf("type" to "number")

        override fun parse(raw: Any): Any = if (raw is Number && raw !is BigDecimal) raw.toDouble() else throw ArgInvalid()
    }

    object Decimal : ArgType() {
        override fun schema(): Map<String, Any?> = mapOf("anyOf" to listOf(mapOf("type" to "number"), mapOf("type" to "string")))

        override fun parse(raw: Any): Any = when (raw) {
            is Number -> BigDecimal(raw.toString())
            is String -> raw.toBigDecimalOrNull() ?: throw ArgInvalid()
            else -> throw ArgInvalid()
        }
    }

    object Flag : ArgType() {
        override fun schema(): Map<String, Any?> = mapOf("type" to "boolean")

        override fun parse(raw: Any): Any = raw as? Boolean ?: throw ArgInvalid()
    }

    class Choice(val values: List<String>) : ArgType() {
        override fun schema(): Map<String, Any?> = mapOf("type" to "string", "enum" to values)

        override fun parse(raw: Any): Any = raw.takeIf { it is String && it in values } ?: throw ArgInvalid()
    }

    /** ISO 8601 시각 — 오프셋이 없으면 UTC 로 본다. */
    object Moment : ArgType() {
        override fun schema(): Map<String, Any?> = mapOf("type" to "string", "format" to "date-time")

        override fun parse(raw: Any): Any {
            if (raw !is String) throw ArgInvalid()
            val text = raw.trim().replace(' ', 'T')
            return runCatching { OffsetDateTime.parse(text).toInstant() }.getOrNull()
                ?: runCatching { LocalDateTime.parse(text).toInstant(ZoneOffset.UTC) }.getOrNull()
                ?: throw ArgInvalid()
        }
    }

    object Day : ArgType() {
        override fun schema(): Map<String, Any?> = mapOf("type" to "string", "format" to "date")

        override fun parse(raw: Any): Any = (raw as? String)?.let { runCatching { LocalDate.parse(it) }.getOrNull() } ?: throw ArgInvalid()
    }

    object TimeOfDay : ArgType() {
        override fun schema(): Map<String, Any?> = mapOf("type" to "string", "format" to "time")

        override fun parse(raw: Any): Any = (raw as? String)?.let { runCatching { LocalTime.parse(it) }.getOrNull() } ?: throw ArgInvalid()
    }

    object Uid : ArgType() {
        override fun schema(): Map<String, Any?> = mapOf("type" to "string", "format" to "uuid")

        override fun parse(raw: Any): Any = (raw as? String)?.let { runCatching { UUID.fromString(it) }.getOrNull() } ?: throw ArgInvalid()
    }

    /** 글 → 글 사전(목록 도구의 `filter`). */
    object TextMap : ArgType() {
        override fun schema(): Map<String, Any?> = mapOf("type" to "object", "additionalProperties" to mapOf("type" to "string"))

        override fun parse(raw: Any): Any {
            if (raw !is Map<*, *> || raw.any { (k, v) -> k !is String || v !is String }) throw ArgInvalid()
            return raw.entries.associate { (k, v) -> k as String to v as String }
        }
    }
}

/**
 * 도구 인자 한 칸. [required] 가 아니고 안 보내면 [default] 가 들어간다([ToolArgs.given] 에는 없다).
 * [nullable] 이 아니면 `null` 을 보낸 것도 틀린 값이다.
 */
class ArgSpec(
    val name: String,
    val type: ArgType,
    val required: Boolean = false,
    val nullable: Boolean = false,
    val default: Any? = null,
    val description: String = "",
) {
    fun schema(): Map<String, Any?> {
        val base = LinkedHashMap(type.schema())
        if (description.isNotEmpty()) base["description"] = description
        val shaped: Map<String, Any?> = if (nullable) {
            linkedMapOf<String, Any?>("anyOf" to listOf(base, mapOf("type" to "null"))).also { if (description.isNotEmpty()) it["description"] = description }
        } else {
            base
        }
        return if (!required && default != null) LinkedHashMap(shaped).also { it["default"] = jsonDefault(default) } else shaped
    }

    private fun jsonDefault(value: Any): Any = if (value is Instant || value is LocalDate || value is LocalTime || value is UUID || value is BigDecimal) value.toString() else value
}

/** 검사를 지난 인자. [given] 은 호출자가 실제로 보낸 이름 — 기본값으로 채운 칸과 가른다. */
class ToolArgs(val values: Map<String, Any?>, val given: Set<String>) {
    operator fun get(name: String): Any? = values[name]

    fun string(name: String): String? = values[name] as String?

    fun long(name: String): Long? = values[name] as Long?

    fun has(name: String): Boolean = name in given

    /** 보낸 칸만(이름 → 값). */
    fun provided(): Map<String, Any?> = values.filterKeys { it in given }
}

enum class Confirm { NONE, KIT, APP }

/**
 * 호출 하나의 문맥(spec/modules/mcp.md 「ToolContext」). [state] 는 호출마다 새 사전이다. 토큰·요청 원문이 로그에 찍히지 않게
 * [toString] 은 주체와 요청 번호만 낸다.
 */
class ToolContext(
    val principal: Principal,
    val tenant: TenantRef?,
    val clock: Clock,
    val requestId: String,
    /** 요청의 검증된 토큰(`kr.co.sandcorp.kit.auth.AccessToken`). 토큰 없이 주체가 정해졌으면 `null`. 타입은 앱이 캐스팅한다 — 이 모듈의 SPI 가 auth 에 묶이지 않게. */
    val access: Any? = null,
    /** 이 호출을 부른 요청(서블릿이면 `HttpServletRequest`). 요청 없는 입구는 `null`. */
    val request: Any? = null,
    val state: MutableMap<String, Any?> = LinkedHashMap(),
    /** `Confirm.APP` 도구가 받은 `confirm_token` 인자. 그 밖의 도구는 늘 `null`. */
    val confirmToken: String? = null,
) {
    fun forCall(confirmToken: String?): ToolContext = ToolContext(principal, tenant, clock, requestId, access, request, LinkedHashMap(), confirmToken)

    override fun toString(): String = "ToolContext(principal=${principal.sub}, requestId=$requestId)"
}

typealias Handler = (ToolContext, ToolArgs) -> Any?

/** 도구 하나(spec/modules/mcp.md 「도구」). */
class Tool(
    val name: String,
    val scope: String,
    val args: List<ArgSpec> = emptyList(),
    val description: String = "",
    val readOnly: Boolean = false,
    val destructive: Boolean = false,
    val idempotent: Boolean = false,
    val title: String = "",
    val confirm: Confirm = Confirm.NONE,
    val preview: Handler? = null,
    val confirmDescription: String = "",
    /** 사람 승인 도구 — 실행하지 않고 승인 큐([ProposalQueue])에 [action] 키로 제안한다. */
    val humanApproval: Boolean = false,
    val action: String = "",
    val handler: Handler,
) {
    fun inputSchema(): Map<String, Any?> {
        val properties = LinkedHashMap<String, Any?>()
        for (arg in args) properties[arg.name] = arg.schema()
        if (confirm != Confirm.NONE) {
            val text = if (confirm == Confirm.APP) confirmDescription.ifEmpty { "앱이 정한 확인 토큰" } else "첫 호출이 돌려준 확인 토큰. 없으면 미리보기만 받는다"
            properties[CONFIRM_ARG] = mapOf("type" to "string", "description" to text)
        }
        val schema = linkedMapOf<String, Any?>("type" to "object", "properties" to properties)
        val required = args.filter { it.required }.map { it.name }
        if (required.isNotEmpty()) schema["required"] = required
        schema["additionalProperties"] = false
        return schema
    }

    fun annotations(): Map<String, Any?> =
        linkedMapOf("readOnlyHint" to readOnly, "destructiveHint" to destructive, "idempotentHint" to idempotent, "openWorldHint" to false)

    fun describe(): Map<String, Any?> = linkedMapOf<String, Any?>(
        "name" to name, "description" to description.ifEmpty { name }, "inputSchema" to inputSchema(), "annotations" to annotations(),
    ).also { if (title.isNotEmpty()) it["title"] = title }

    /** 보낸 인자를 검사해 [ToolArgs] 로. 틀린 칸은 `fields` 로 모아 돌려준다. */
    fun parse(raw: Map<String, Any?>): ToolArgs {
        val bad = LinkedHashMap<String, List<String>>()
        val known = args.associateBy { it.name }
        for (key in raw.keys.sorted()) if (key !in known) bad[key] = INVALID
        val values = LinkedHashMap<String, Any?>()
        for (arg in args) {
            if (arg.name !in raw) {
                if (arg.required) bad[arg.name] = INVALID else values[arg.name] = arg.default
                continue
            }
            val value = raw[arg.name]
            if (value == null) {
                if (arg.nullable) values[arg.name] = null else bad[arg.name] = INVALID
                continue
            }
            try {
                values[arg.name] = arg.type.parse(value)
            } catch (_: ArgInvalid) {
                bad[arg.name] = INVALID
            }
        }
        if (bad.isNotEmpty()) throw InvalidToolArgs(bad)
        return ToolArgs(values, raw.keys.filter { it in known }.toSet())
    }

    private companion object {
        val INVALID = listOf("invalid_args")
    }
}

class InvalidToolArgs(val fields: Map<String, List<String>>) : RuntimeException(null, null, false, false)

/** 도구를 내놓는 쪽(스프링 빈 — 모델 도구 묶음·앱 도구 묶음). */
fun interface McpTools {
    fun tools(): List<Tool>
}

/** 사람 승인 큐 — `approval=human` 도구가 실행 대신 제안을 만든다(ai 모듈이 구현). */
fun interface ProposalQueue {
    /** 제안을 만들고 제안 번호를 돌려준다. */
    fun propose(principal: Principal, action: String, payload: Map<String, Any?>): Any
}

/** 도구 등록부 — 이름 → 도구. 겹치면 등록 오류. */
class ToolRegistry(sources: List<McpTools> = emptyList()) {
    private val tools = LinkedHashMap<String, Tool>()

    init {
        sources.flatMap { it.tools() }.forEach(::register)
    }

    fun register(tool: Tool): Tool {
        validate(tool)
        if (tools.putIfAbsent(tool.name, tool) != null) throw KitConfigError("MCP 도구 이름이 겹친다: ${tool.name}")
        return tool
    }

    fun all(): List<Tool> = tools.values.sortedBy { it.name }

    fun find(name: String): Tool? = tools[name]

    /** 실효 스코프로 부를 수 있는 도구만. */
    fun visible(scopes: Set<String>): List<Tool> = all().filter { Scopes.has(scopes, it.scope) }

    /** 시험 전용 — [extra] 를 잠깐 더했다가 뺀다. */
    fun <T> registered(vararg extra: Tool, block: () -> T): T {
        val added = extra.filter { tools.putIfAbsent(it.name, it) == null }
        try {
            return block()
        } finally {
            added.forEach { tools.remove(it.name) }
        }
    }

    private fun validate(tool: Tool) {
        fun fail(text: String): Nothing = throw KitConfigError("MCP 도구 ${tool.name}: $text")
        if (!NAME.matches(tool.name)) throw KitConfigError("MCP 도구 이름 형식: '${tool.name}'")
        if (tool.args.any { it.name == CONFIRM_ARG }) fail("인자 이름 $CONFIRM_ARG 는 예약어")
        if (tool.args.map { it.name }.toSet().size != tool.args.size) fail("인자 이름이 겹친다")
        if (!Scopes.isScope(tool.scope)) fail("구체 스코프가 아니다 '${tool.scope}'")
        if (tool.humanApproval && tool.action.isEmpty()) fail("approval='human' 은 action 키가 필요하다")
        if (tool.confirm == Confirm.APP && tool.preview != null) fail("confirm='app' 은 미리보기를 하지 않아 preview 를 둘 수 없다")
        if (tool.humanApproval && tool.confirm != Confirm.NONE) fail("approval 과 confirm 은 함께 쓰지 않는다")
    }
}
