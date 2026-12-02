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

/** 관문이 요청을 보내지 않았다 — 호출 전체에서 요청 바이트가 0 일 때만 난다. */
class OutboundRefused(val reason: RefusalReason, message: String = "") :
    Rejected(message.ifEmpty { "바깥 요청을 보내지 않는다(${reason.wire})" }, extra = mapOf("reason" to reason.wire)) {
    override val defaultCode: String get() = "outbound_refused"
}

/** 바깥 요청이 실패했다. `effect=possible` 이면 받는 쪽에서 효과가 났을 수 있다. */
class OutboundFailed(val stage: Stage, val effect: Effect, val reason: String = "", message: String = "") :
    Transient(
        message.ifEmpty { "바깥 요청 실패(${stage.wire}, ${effect.wire})" },
        extra = mapOf("stage" to stage.wire, "effect" to effect.wire) + (if (reason.isNotEmpty()) mapOf("reason" to reason) else emptyMap()),
    ) {
    override val defaultCode: String get() = "outbound_failed"
}
