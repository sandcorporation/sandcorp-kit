"""인증 오류(spec/modules/core.md 「오류 코드」)."""

from sandcorp_kit.core.errors import Conflict, NotFound, NotPermitted, Rejected


class InvalidCredentials(NotPermitted):
    """아이디·비밀번호·TOTP 코드가 틀렸다. 어느 것이 틀렸는지 말하지 않는다."""

    code = "invalid_credentials"
    status = 401


class LoginLocked(NotPermitted):
    code = "login_locked"
    status = 429


class ReauthRequired(NotPermitted):
    """최근 인증(기본 10분)이 필요한 동작. `POST reauth/` 뒤 다시 한다."""

    code = "reauth_required"
    status = 401


class InvalidResetToken(Rejected):
    code = "invalid_token"
    status = 400


class AmbiguousCredentials(Rejected):
    """한 요청에 세션 쿠키와 Bearer 가 함께 왔다."""

    code = "ambiguous_credentials"
    status = 400
    security = True


class UnknownProvider(NotFound):
    """설정 `PROVIDERS` 에 없는 소셜 제공자."""

    code = "unknown_provider"
    status = 404


class SocialLoginFailed(Rejected):
    """소셜 로그인 콜백을 받지 않았다. 까닭은 보안 기록에만 남긴다(`extra.reason` 은 단계 이름)."""

    code = "social_login_failed"
    status = 400


class IdentityNotLinked(NotPermitted):
    """이 외부 신원에 연결된 사용자가 없고 가입 정책(`ON_FIRST_SOCIAL_LOGIN`)도 받지 않았다."""

    code = "identity_not_linked"
    status = 401


class IdentityInUse(Conflict):
    code = "identity_in_use"
    status = 409


class LastIdentity(Conflict):
    """비밀번호가 없는 사용자의 마지막 외부 신원은 끊지 못한다."""

    code = "last_identity"
    status = 409
