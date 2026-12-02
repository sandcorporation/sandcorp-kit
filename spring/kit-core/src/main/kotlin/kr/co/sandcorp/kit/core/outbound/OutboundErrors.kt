package kr.co.sandcorp.kit.core.outbound

import kr.co.sandcorp.kit.core.errors.Rejected
import kr.co.sandcorp.kit.core.errors.Transient

// 관문 오류 — 거부(바이트 0)와 실패(효과 확실성). spec/modules/core.md 「안전한 외부 HTTP」.

enum class RefusalReason(val wire: String) {
    SCHEME("scheme"), HOST("host"), USERINFO("userinfo"), PORT("port"), PRIVATE_ADDRESS("private_address"),
    ORIGIN("origin"), CREDENTIALS("credentials"), REDIRECT("redirect"),
}

enum class Stage(val wire: String) {
    RESOLVE("resolve"), CONNECT("connect"), TLS("tls"), SEND("send"), HEADERS("headers"), BODY("body"), DECODE("decode"), REDIRECT("redirect"),
}

enum class Effect(val wire: String) { NONE("none"), POSSIBLE("possible") }

/** 요청 바이트를 쓰기 전 단계 — 여기서 난 실패는 효과가 없다. */
private val BEFORE_BYTES = setOf(Stage.RESOLVE, Stage.CONNECT, Stage.TLS)

fun effectOf(stage: Stage): Effect = if (stage in BEFORE_BYTES) Effect.NONE else Effect.POSSIBLE

private fun <E : Enum<E>> wire(values: Array<E>, text: String, of: (E) -> String): E =
    values.firstOrNull { of(it) == text } ?: throw IllegalArgumentException("모르는 값: $text")

/** 관문이 요청을 보내지 않았다 — 호출 전체에서 요청 바이트가 0 일 때만 난다. 생성자는 벡터가 쓰는 글(wire) 값을 받는다. */
class OutboundRefused(reason: String, message: String = "") :
    Rejected(message.ifEmpty { "바깥 요청을 보내지 않는다($reason)" }, extra = mapOf("reason" to reason)) {
    constructor(reason: RefusalReason, message: String = "") : this(reason.wire, message)

    val reason: RefusalReason = wire(RefusalReason.entries.toTypedArray(), reason) { it.wire }

    override val defaultCode: String get() = "outbound_refused"
}

/** 바깥 요청이 실패했다. `effect=possible` 이면 받는 쪽에서 효과가 났을 수 있다. 생성자는 벡터가 쓰는 글(wire) 값을 받는다. */
class OutboundFailed(stage: String, effect: String, val reason: String = "", message: String = "") :
    Transient(
        message.ifEmpty { "바깥 요청 실패($stage, $effect)" },
        extra = mapOf("stage" to stage, "effect" to effect) + (if (reason.isNotEmpty()) mapOf("reason" to reason) else emptyMap()),
    ) {
    constructor(stage: Stage, effect: Effect, reason: String = "", message: String = "") : this(stage.wire, effect.wire, reason, message)

    val stage: Stage = wire(Stage.entries.toTypedArray(), stage) { it.wire }
    val effect: Effect = wire(Effect.entries.toTypedArray(), effect) { it.wire }

    override val defaultCode: String get() = "outbound_failed"
}
