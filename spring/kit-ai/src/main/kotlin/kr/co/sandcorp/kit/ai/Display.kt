package kr.co.sandcorp.kit.ai

import kr.co.sandcorp.kit.core.ext.KitSlotResolver
import kr.co.sandcorp.kit.core.ext.UnknownKey
import kr.co.sandcorp.kit.mcp.Tool

/** 키트가 이름을 정하는 것: 연결 종류·채널·상태·시험용 제공자. */
val KIT_LABELS: Map<String, String> = mapOf(
    "kind:mcp" to "외부 AI 도구",
    "kind:notify" to "알림",
    "kind:ai" to "AI",
    "channel:alimtalk" to "카카오 알림톡",
    "channel:sms" to "문자(SMS)",
    "channel:lms" to "문자(LMS)",
    "channel:email" to "이메일",
    "channel:fake" to "시험용 발송",
    "provider:fake" to "시험용 AI",
    "provider:anthropic" to "Anthropic",
    "provider:openai" to "OpenAI",
    "status:configured" to "연결됨",
    "status:active" to "사용 중",
    "status:disabled" to "꺼짐",
    "status:fake" to "시험 연결",
)

/** 화면의 사람 읽는 이름 — 설정 `labels` → 키트가 아는 이름(`<prefix>:<name>`) → 코드 그대로. */
class Labels(private val settings: () -> AiSettings) {
    fun label(name: String, prefix: String = ""): String = settings().labels[name] ?: KIT_LABELS[if (prefix.isEmpty()) name else "$prefix:$name"] ?: name
}

/** 조사 「로/으로」 — 받침으로 고른다. 괄호로 끝나면 괄호 앞 글자로 본다. 한글로 끝나지 않으면 null(조사 없는 꼴을 쓴다). */
fun roParticle(word: String): String? {
    var text = word.trimEnd()
    while (text.endsWith(")") && '(' in text) text = text.substring(0, text.lastIndexOf('(')).trimEnd()
    if (text.isEmpty()) return null
    val code = text.last().code - 0xAC00
    if (code !in 0 until 11172) return null
    return if (code % 28 in listOf(0, 8)) "로" else "으로"
}

/** 연결 한 줄 — 비밀(API 키·클라이언트 비밀)은 싣지 않는다. */
data class Connection(val kind: String, val name: String, val status: String, val scopes: List<String> = emptyList(), val detail: Map<String, Any?> = emptyMap())

/** 연결 목록의 `ai` 항목 — 제공자(경로가 부르는 이름)마다 용도·모델, 상태는 유효 바인딩의 fake 여부. */
fun aiConnections(settings: AiSettings, resolver: KitSlotResolver): List<Connection> {
    val providers = sortedMapOf<String, Pair<MutableSet<String>, MutableSet<String>>>()
    for ((purpose, names) in settings.routes) {
        for (name in names) {
            val slot = providers.getOrPut(name.substringBefore(':')) { sortedSetOf<String>() to sortedSetOf<String>() }
            slot.first += purpose
            slot.second += name.substringAfter(':', "")
        }
    }
    return providers.map { (provider, slot) ->
        val fake = try {
            resolver.describe(AiSlots.PROVIDER, provider).fake
        } catch (e: RuntimeException) {
            false // 모르는 이름은 점검(E001) 몫
        }
        Connection("ai", provider, if (fake) "fake" else "configured", emptyList(), mapOf("purposes" to slot.first.toList(), "models" to slot.second.toList()))
    }
}

/** 화면용 연결 — 표시 이름과 권한 범위(할 수 있는 일, 사람 말). */
fun shownConnection(connection: Connection, labels: Labels): Map<String, Any?> {
    val prefix = mapOf("notify" to "channel", "ai" to "provider")[connection.kind].orEmpty()
    val name = labels.label(connection.name, prefix)
    val abilities = when (connection.kind) {
        "notify" -> listOf(roParticle(name)?.let { "$name$it 알림 보내기" } ?: "알림 보내기 · $name")
        "ai" -> (connection.detail["purposes"] as? List<*>).orEmpty().map { "${labels.label(it.toString())} 작성" }
        else -> connection.scopes.map { labels.label(it) }
    }
    return linkedMapOf(
        "kind" to connection.kind, "name" to connection.name, "status" to connection.status, "scopes" to connection.scopes, "detail" to connection.detail,
        "label" to name, "kind_label" to labels.label(connection.kind, "kind"), "status_label" to labels.label(connection.status, "status"), "abilities" to abilities,
    )
}

/** 시스템 점검 — 용도 경로의 제공자(`kit_ai.E001`)·단가(`E002`)와 사람 승인 MCP 도구의 동작(`E003`). */
object AiChecks {
    fun routes(settings: AiSettings, resolver: KitSlotResolver): List<String> {
        val errors = mutableListOf<String>()
        for ((_, names) in settings.routes) {
            for (name in names) {
                val known = try {
                    resolver.describe(AiSlots.PROVIDER, name.substringBefore(':'))
                    true
                } catch (e: UnknownKey) {
                    false
                } catch (e: RuntimeException) {
                    true // 이름은 안다 — 바인딩 문제는 kit_core.E151 이 알린다
                }
                if (!known) errors += "kit_ai.E001"
                if (name !in settings.prices) errors += "kit_ai.E002"
            }
        }
        return errors
    }

    /** MCP `approval=human` 도구마다 동작이 등록돼 있고 스코프가 같아야 한다. */
    fun approvalTools(tools: Collection<Tool>, actions: ActionRegistry): List<String> = tools.filter { it.humanApproval }.mapNotNull { tool ->
        val action = try {
            actions.find(tool.action)
        } catch (e: UnknownAction) {
            return@mapNotNull "kit_ai.E003"
        }
        if (action.scope != tool.scope) "kit_ai.E003" else null
    }
}

/** HTTP 응답 모양(`spec/modules/ai.md` 「HTTP」). */
class AiJson(private val actions: ActionRegistry, private val labels: Labels) {
    fun run(run: AiRun): Map<String, Any?> = linkedMapOf(
        "id" to run.id,
        "purpose" to run.purpose,
        "prompt_version" to run.promptVersion?.let { mapOf("key" to it.key, "version" to it.version) },
        "provider" to run.provider,
        "model" to run.model,
        "input_ref" to run.inputRef,
        "input_digest" to run.inputDigest,
        "output" to run.output,
        "usage" to run.usage,
        "cost_krw" to run.costKrw.toPlainString(),
        "latency_ms" to run.latencyMs,
        "status" to run.status.name.lowercase(),
        "error" to run.error,
        "principal_kind" to run.principalKind,
        "fallback_from" to run.fallbackFrom?.id,
        "created_at" to run.createdAt.toString(),
    )

    fun actionLabel(key: String): String {
        val named = labels.label(key)
        if (named != key) return named
        return try {
            actions.find(key).description.ifEmpty { key }
        } catch (e: UnknownAction) {
            key
        }
    }

    fun proposal(proposal: Proposal): Map<String, Any?> {
        val shown = try {
            actions.find(proposal.actionKey).shown(proposal.payload)
        } catch (e: UnknownAction) {
            null
        }
        return linkedMapOf(
            "id" to proposal.id,
            "action" to proposal.actionKey,
            "action_label" to actionLabel(proposal.actionKey),
            "target" to if (proposal.targetType.isEmpty()) null else mapOf("type" to proposal.targetType, "id" to proposal.targetId),
            "preview" to shown,
            "draft_text" to proposal.draftText,
            "reason" to proposal.reason,
            "ai_run" to proposal.aiRun?.id,
            "ai_draft" to (proposal.aiRun != null),
            "origin" to proposal.origin,
            "rule" to proposal.rule?.id,
            "requested_by_user" to proposal.requestedByUser,
            "requested_via" to proposal.requestedVia,
            "status" to proposal.status,
            "version" to proposal.version,
            "decision_kind" to proposal.decisionKind.ifEmpty { null },
            "decided_by_user" to proposal.decidedByUser.ifEmpty { null },
            "decided_at" to proposal.decidedAt?.toString(),
            "decision_note" to proposal.decisionNote,
            "edited" to proposal.edited,
            "failure" to proposal.failure.ifEmpty { null },
            "result" to proposal.result,
            "expires_at" to proposal.expiresAt.toString(),
            "created_at" to proposal.createdAt.toString(),
        )
    }

    fun rule(rule: Rule, stats: Rules.Stats): Map<String, Any?> = linkedMapOf(
        "id" to rule.id,
        "name" to rule.name,
        "trigger" to rule.trigger,
        "trigger_label" to labels.label(rule.trigger),
        "condition" to rule.condition,
        "purpose" to rule.purpose,
        "purpose_label" to labels.label(rule.purpose),
        "action" to rule.actionKey,
        "action_label" to actionLabel(rule.actionKey),
        "mode" to rule.mode,
        "scopes" to rule.scopes,
        "enabled" to rule.enabled,
        "owner" to rule.owner,
        "version" to rule.version,
        "runs_7d" to stats.runs7d,
        "auto_7d" to stats.auto7d,
        "pending" to stats.pending,
        "failed_7d" to stats.failed7d,
        "updated_at" to rule.updatedAt.toString(),
    )

    fun ruleRun(run: RuleRun): Map<String, Any?> = linkedMapOf(
        "id" to run.id,
        "event" to run.event,
        "status" to run.status,
        "failure" to run.failure.ifEmpty { null },
        "ai_run" to run.aiRun?.id,
        "proposal" to run.proposal?.id,
        "attempts" to run.attempts,
        "created_at" to run.createdAt.toString(),
        "finished_at" to run.finishedAt?.toString(),
    )
}

