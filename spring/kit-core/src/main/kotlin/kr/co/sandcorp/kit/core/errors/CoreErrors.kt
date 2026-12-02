package kr.co.sandcorp.kit.core.errors

// 코어 오류 클래스(`spec/modules/core.md` 「오류 계약표」). 모듈별 오류는 그 모듈이 같은 꼴로 더한다.

class Unauthenticated(message: String = "", code: String? = null, fields: FieldErrors = emptyMap(), extra: Map<String, String> = emptyMap()) :
    NotPermitted(message, code, fields, extra) {
    override val defaultCode: String get() = "unauthenticated"
    override val status: Int get() = 401
}

/** 주체에게 그 동작의 스코프가 없다. 보안 기록에 남는다. MCP 감사는 `denied`. */
class InsufficientScope(message: String = "", code: String? = null, fields: FieldErrors = emptyMap(), extra: Map<String, String> = emptyMap()) :
    NotPermitted(message, code, fields, extra) {
    override val defaultCode: String get() = "insufficient_scope"
    override val security: Boolean get() = true
    override val audit: String get() = "denied"
}

class InvalidArgs(message: String = "", code: String? = null, fields: FieldErrors = emptyMap(), extra: Map<String, String> = emptyMap()) :
    Rejected(message, code, fields, extra) {
    override val defaultCode: String get() = "invalid_args"
}

/** 목록 쿼리가 허용 목록 밖이거나 읽을 수 없는 필드를 썼거나 값이 틀렸다. */
class InvalidFilter(message: String = "", code: String? = null, fields: FieldErrors = emptyMap(), extra: Map<String, String> = emptyMap()) :
    Rejected(message, code, fields, extra) {
    override val defaultCode: String get() = "invalid_filter"
}

/** keyset `cursor` 가 위조됐거나 다른 목록 쿼리의 것이다. */
class InvalidCursor(message: String = "", code: String? = null, fields: FieldErrors = emptyMap(), extra: Map<String, String> = emptyMap()) :
    Rejected(message, code, fields, extra) {
    override val defaultCode: String get() = "invalid_cursor"
}

/** 선택 모듈이 없어 못 하는 기능. 본문에 `module` 을 더한다. */
class FeatureUnavailable(module: String, message: String = "") :
    Rejected(message.ifEmpty { "$module 모듈이 설치되지 않았다" }, extra = mapOf("module" to module)) {
    override val defaultCode: String get() = "feature_unavailable"
    override val status: Int get() = 501
}

/** 다중 테넌트에서 문맥 없이 테넌트 행을 읽거나 쓰려 했다. */
class NoTenantContext(message: String = "", code: String? = null, fields: FieldErrors = emptyMap(), extra: Map<String, String> = emptyMap()) :
    Rejected(message, code, fields, extra), TenantError {
    override val defaultCode: String get() = "tenant_required"
}

/** 다른 테넌트의 행을 가리키는 FK·테넌트 값을 쓰려 했다. */
class CrossTenantReference(message: String = "", code: String? = null, fields: FieldErrors = emptyMap(), extra: Map<String, String> = emptyMap()) :
    Rejected(message, code, fields, extra), TenantError {
    override val defaultCode: String get() = "cross_tenant_reference"
}

/** 테넌트 후보(토큰·헤더·서브도메인)가 서로 다르다. */
class TenantMismatch(message: String = "", code: String? = null, fields: FieldErrors = emptyMap(), extra: Map<String, String> = emptyMap()) :
    NotPermitted(message, code, fields, extra), TenantError {
    override val defaultCode: String get() = "tenant_mismatch"
    override val status: Int get() = 400
    override val security: Boolean get() = true
}

/** 없는·정지된 테넌트이거나 세션 사용자의 활성 멤버십이 없다. */
class TenantForbidden(message: String = "", code: String? = null, fields: FieldErrors = emptyMap(), extra: Map<String, String> = emptyMap()) :
    NotPermitted(message, code, fields, extra), TenantError {
    override val defaultCode: String get() = "tenant_forbidden"
    override val security: Boolean get() = true
}

/** 전이표에 없는 전이. `extra` 에 `current`·`edge`. */
class IllegalTransition(message: String = "", code: String? = null, fields: FieldErrors = emptyMap(), extra: Map<String, String> = emptyMap()) :
    Conflict(message, code, fields, extra) {
    override val defaultCode: String get() = "illegal_transition"
}

class UnknownSetting(message: String = "", code: String? = null, fields: FieldErrors = emptyMap(), extra: Map<String, String> = emptyMap()) :
    Rejected(message, code, fields, extra) {
    override val defaultCode: String get() = "unknown_setting"
}

class OpsNotMigrated(message: String = "", code: String? = null, fields: FieldErrors = emptyMap(), extra: Map<String, String> = emptyMap()) :
    Conflict(message, code, fields, extra) {
    override val defaultCode: String get() = "ops_not_migrated"
}

/** 수신 기한 밖 사건 — `emit`·배달·재큐가 거부한다. */
class EventTooOld(message: String = "", code: String? = null, fields: FieldErrors = emptyMap(), extra: Map<String, String> = emptyMap()) :
    Rejected(message, code, fields, extra) {
    override val defaultCode: String get() = "event_too_old"
}

class InvalidBinding(message: String = "", code: String? = null, fields: FieldErrors = emptyMap(), extra: Map<String, String> = emptyMap()) :
    Rejected(message, code, fields, extra) {
    override val defaultCode: String get() = "invalid_binding"
}

/** `bind()` — 그 테넌트가 계정 `TENANTS` 밖이다. 보안 기록에 남는다. */
class AccountNotAllowed(message: String = "", code: String? = null, fields: FieldErrors = emptyMap(), extra: Map<String, String> = emptyMap()) :
    NotPermitted(message, code, fields, extra) {
    override val defaultCode: String get() = "account_not_allowed"
    override val security: Boolean get() = true
}

/** 관문이 요청을 보내지 않았다 — 호출 전체에서 요청 바이트가 0 일 때만 난다. */
class OutboundRefused(val reason: String, message: String = "") :
    Rejected(message.ifEmpty { "바깥 요청을 보내지 않는다($reason)" }, extra = mapOf("reason" to reason)) {
    override val defaultCode: String get() = "outbound_refused"
}

/** 바깥 요청이 실패했다. `effect=possible` 이면 받는 쪽에서 효과가 났을 수 있다. */
class OutboundFailed(val stage: String, val effect: String, val reason: String = "", message: String = "") :
    Transient(
        message.ifEmpty { "바깥 요청 실패($stage, $effect)" },
        extra = mapOf("stage" to stage, "effect" to effect) + if (reason.isEmpty()) emptyMap() else mapOf("reason" to reason),
    ) {
    override val defaultCode: String get() = "outbound_failed"
}

class InvalidPhone(val reason: String, message: String = "", kind: String = "") :
    Rejected(
        message.ifEmpty { "전화번호가 아니다($reason)" },
        extra = mapOf("reason" to reason) + if (kind.isEmpty()) emptyMap() else mapOf("kind" to kind),
    ) {
    override val defaultCode: String get() = "invalid_phone"
}
