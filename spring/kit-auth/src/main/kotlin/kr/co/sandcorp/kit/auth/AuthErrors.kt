package kr.co.sandcorp.kit.auth

import kr.co.sandcorp.kit.core.errors.Conflict
import kr.co.sandcorp.kit.core.errors.NotFound
import kr.co.sandcorp.kit.core.errors.NotPermitted
import kr.co.sandcorp.kit.core.errors.Rejected

// auth 오류 계약표(`spec/modules/auth.md`) — code·상태는 Django 판과 같다.

class InvalidCredentials(message: String = "") : NotPermitted(message) {
    override val defaultCode: String get() = "invalid_credentials"
    override val status: Int get() = 401
    override val security: Boolean get() = true
}

class LoginLocked(message: String = "") : NotPermitted(message) {
    override val defaultCode: String get() = "login_locked"
    override val status: Int get() = 429
    override val security: Boolean get() = true
}

class ReauthRequired(message: String = "") : NotPermitted(message) {
    override val defaultCode: String get() = "reauth_required"
    override val status: Int get() = 401
}

class InvalidResetToken(message: String = "") : Rejected(message) {
    override val defaultCode: String get() = "invalid_token"
}

class UnknownProvider(message: String = "") : NotFound(message) {
    override val defaultCode: String get() = "unknown_provider"
}

class SocialLoginFailed(message: String, val reason: String) : Rejected(message, extra = mapOf("reason" to reason)) {
    override val defaultCode: String get() = "social_login_failed"
    override val security: Boolean get() = true
}

class IdentityNotLinked(message: String = "") : NotPermitted(message) {
    override val defaultCode: String get() = "identity_not_linked"
    override val status: Int get() = 401
}

class IdentityInUse(message: String = "") : Conflict(message) {
    override val defaultCode: String get() = "identity_in_use"
}

class LastIdentity(message: String = "") : Conflict(message) {
    override val defaultCode: String get() = "last_identity"
}

/** 세션 쿠키와 Bearer 를 한 요청에 함께 보냈다. */
class AmbiguousCredentials(message: String = "") : Rejected(message) {
    override val defaultCode: String get() = "ambiguous_credentials"
}
