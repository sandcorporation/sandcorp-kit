package kr.co.sandcorp.kit.core.errors

/** 칸 이름 → 오류 code 목록(오류 형식의 `fields`). */
typealias FieldErrors = Map<String, List<String>>

/**
 * 오류 형식(`spec/modules/core.md` 「오류 형식」)으로 답할 수 있는 키트 오류.
 *
 * 하위 클래스는 갈래 여섯([Rejected]·[NotFound]·[Conflict]·[NotPermitted]·[NeedsHuman]·[Transient]) 중
 * 정확히 하나를 상속한다. code·상태는 클래스가 정하고, 갈래는 워커·MCP 의 기본 처리만 정한다.
 */
abstract class KitException(
    message: String = "",
    code: String? = null,
    fields: FieldErrors = emptyMap(),
    extra: Map<String, String> = emptyMap(),
) : RuntimeException(message) {
    /** 클래스가 정한 기본 code. */
    protected abstract val defaultCode: String

    /** HTTP 상태. */
    abstract val status: Int

    private val dynamicCode: String? = code

    /** 동적 code — 계약표에 선언한 것만(Django 와 같은 규칙). */
    val code: String get() = dynamicCode ?: defaultCode

    val fields: FieldErrors = fields.mapValues { it.value.toList() }
    val extra: Map<String, String> = extra.toMap()

    /** 참이면 이 오류로 끝난 요청을 보안 기록에 남긴다. */
    open val security: Boolean get() = false

    /** MCP 도구 호출 감사의 결과(`tool_error`·`denied`). 갈래가 아니라 클래스가 정한다. */
    open val audit: String get() = "tool_error"

    /** 응답에 더할 머리(`WWW-Authenticate`·`Retry-After`). */
    open fun headers(): Map<String, String> = emptyMap()
}

/** 테넌트 문맥 오류의 표지(갈래 아님). 하위는 갈래 하나와 이 표지를 함께 상속한다. */
interface TenantError

/** 배포 설정·선언이 틀렸다(갈래 밖). 공개 경계는 `internal_error` 로만 답하고 원인은 운영 로그·알림에 남긴다. */
open class KitConfigError(message: String = "", cause: Throwable? = null) : RuntimeException(message, cause)

/** Python `KeyError` 도 되는 설정 오류의 표지(벡터 `also: KeyError`) — JVM 에는 다중 클래스 상속이 없어 인터페이스로 둔다. */
interface KeyLookupError

/** Python `ValueError` 도 되는 오류의 표지(벡터 `also: ValueError`). */
interface ValueLookupError

// --- 갈래 ---

/** 입력·업무 규칙 위반. 같은 입력으로 다시 해도 같다. */
open class Rejected(
    message: String = "",
    code: String? = null,
    fields: FieldErrors = emptyMap(),
    extra: Map<String, String> = emptyMap(),
) : KitException(message, code, fields, extra) {
    override val defaultCode: String get() = "rejected"
    override val status: Int get() = 400

    companion object {
        /** 칸 하나의 거부 — `fields={field: [code]}`, `code` 도 같은 값. */
        fun at(field: String, code: String, message: String): Rejected =
            Rejected(message, code = code, fields = mapOf(field to listOf(code)))
    }
}

/** 없는 대상. 다른 테넌트의 행도 이것이다(존재를 드러내지 않는다). */
open class NotFound(
    message: String = "",
    code: String? = null,
    fields: FieldErrors = emptyMap(),
    extra: Map<String, String> = emptyMap(),
) : KitException(message, code, fields, extra) {
    override val defaultCode: String get() = "not_found"
    override val status: Int get() = 404
}

/** 지금 상태로는 못 한다(전이 불가·남이 먼저 바꿈·이미 함). 다시 읽고 판단하면 달라질 수 있다. */
open class Conflict(
    message: String = "",
    code: String? = null,
    fields: FieldErrors = emptyMap(),
    extra: Map<String, String> = emptyMap(),
) : KitException(message, code, fields, extra) {
    override val defaultCode: String get() = "conflict"
    override val status: Int get() = 409
}

/** 인증·권한·테넌트 경계 거부. */
open class NotPermitted(
    message: String = "",
    code: String? = null,
    fields: FieldErrors = emptyMap(),
    extra: Map<String, String> = emptyMap(),
) : KitException(message, code, fields, extra) {
    override val defaultCode: String get() = "forbidden"
    override val status: Int get() = 403
}

/** 자동으로 더 갈 수 없다(결과를 모름·운영자 확인). 실패로 세지 않는다. */
open class NeedsHuman(
    message: String = "",
    code: String? = null,
    fields: FieldErrors = emptyMap(),
    extra: Map<String, String> = emptyMap(),
) : KitException(message, code, fields, extra) {
    override val defaultCode: String get() = "needs_human"
    override val status: Int get() = 500
}

/** 일시 장애. 시간이 지나면 될 수 있다. [retryAfter] 가 있으면 `Retry-After`. */
open class Transient(
    message: String = "",
    code: String? = null,
    fields: FieldErrors = emptyMap(),
    extra: Map<String, String> = emptyMap(),
    val retryAfter: Int? = null,
) : KitException(message, code, fields, extra) {
    override val defaultCode: String get() = "unavailable"
    override val status: Int get() = 503
    override fun headers(): Map<String, String> = retryAfter?.let { mapOf("Retry-After" to it.toString()) } ?: emptyMap()
}

val BRANCHES: List<Class<out KitException>> =
    listOf(Rejected::class.java, NotFound::class.java, Conflict::class.java, NotPermitted::class.java, NeedsHuman::class.java, Transient::class.java)

/** 오류가 속한 갈래. 갈래 밖이면 null. */
fun branchOf(type: Class<out KitException>): Class<out KitException>? =
    BRANCHES.singleOrNull { it.isAssignableFrom(type) }

/** 예외 사슬 안의 키트 오류 — Hibernate·Spring 이 감싼 것(저장 때 테넌트 가드가 던진 오류 등)을 푼다. */
fun Throwable.kitCause(): KitException? {
    var current: Throwable? = this
    val seen = mutableSetOf<Throwable>()
    while (current != null && seen.add(current)) {
        if (current is KitException) return current
        current = current.cause
    }
    return null
}
