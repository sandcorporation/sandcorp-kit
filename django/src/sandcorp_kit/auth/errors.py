"""인증 오류(spec/modules/core.md 「오류 코드」)."""

from sandcorp_kit.core.errors import KitError


class InvalidCredentials(KitError):
    """아이디·비밀번호·TOTP 코드가 틀렸다. 어느 것이 틀렸는지 말하지 않는다."""

    code = "invalid_credentials"
    status = 401


class LoginLocked(KitError):
    code = "login_locked"
    status = 429


class ReauthRequired(KitError):
    """최근 인증(기본 10분)이 필요한 동작. `POST reauth/` 뒤 다시 한다."""

    code = "reauth_required"
    status = 401


class InvalidResetToken(KitError):
    code = "invalid_token"
    status = 400


class AmbiguousCredentials(KitError):
    """한 요청에 세션 쿠키와 Bearer 가 함께 왔다."""

    code = "ambiguous_credentials"
    status = 400
    security = True
