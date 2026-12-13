"""세션 로그인 서비스(spec/modules/auth.md 「세션 로그인」).

- 비밀번호 → (TOTP 가 켜졌으면) 코드 → `django.contrib.auth.login`(세션 ID 재발급).
- 실패 잠금: 같은 아이디 실패가 창(15분) 안에 5회면 맞는 비밀번호도 `login_locked`.
- 최근 인증: 로그인·재인증 시각을 세션에 두고 민감 동작이 10분 안인지 본다.
- 비밀번호가 바뀌면 Django 세션 인증 해시가 달라져 그 사용자의 다른 세션이 다음 요청에서 끊긴다.
"""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING, Literal

from django.contrib import auth as django_auth
from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ImproperlyConfigured, ValidationError
from django.core.mail import send_mail
from django.db import transaction
from django.http import HttpRequest

from sandcorp_kit.audit.record import record_change
from sandcorp_kit.audit.security import refuse
from sandcorp_kit.auth import end_session
from sandcorp_kit.auth.conf import auth_settings, login_id_in_audit
from sandcorp_kit.auth.crypto import decrypt, encrypt, hash_secret, new_secret
from sandcorp_kit.auth.errors import (
    InvalidCredentials,
    InvalidResetToken,
    LoginLocked,
    ReauthRequired,
)
from sandcorp_kit.auth.models import LoginFailure, PasswordResetToken, TotpDevice
from sandcorp_kit.auth.signals import password_changed
from sandcorp_kit.auth.totp import match_step, new_totp_secret, provisioning_uri
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.errors import InvalidArgs, Unauthenticated

if TYPE_CHECKING:
    # 스텁은 `AUTH_USER_MODEL` 을 이 이름으로 푼다. 실행 때는 고객 사용자 모델 무엇이든 된다.
    from django.contrib.auth.models import User as AbstractBaseUser

AUTH_AT = "kit_auth_at"
_PENDING = "kit_auth_pending"
# 로그인한 방법(`password`·`social:<제공자>`)과, 제공자 세션을 끝낼 때 쓰는 ID 토큰(검증을 통과한
# 것만, 돌려줄 주소를 켠 제공자의 로그인이 끝난 세션에만). 토큰은 서버 쪽 세션에만 둔다.
METHOD = "kit_auth_method"
ID_TOKEN = "kit_auth_id_token"
LoginStep = Literal["ok", "totp_required"]


def _lock_key(username: str) -> str:
    return hash_secret("login:" + username.strip().lower())


def _audit_meta(username: str) -> dict[str, object]:
    """실패·잠금 감사 `meta` 의 아이디 칸 — `LOGIN_ID_IN_AUDIT` 에 따라 원문·해시·없음.

    `hash` 는 잠금 키와 다른 용도 접두로 해시해, 감사의 값으로 잠금 표(`LoginFailure.key`)를
    거슬러 찾을 수 없다. 같은 아이디는 같은 값이라 반복 시도는 묶인다.
    모르는 값·`AUTH` 형식 오류는 시스템 검사(`kit_auth.E002`)가 기동 때 막는다.
    그래도 오면 적게 남기는 쪽(없음).
    """
    try:
        mode = login_id_in_audit()
    except ImproperlyConfigured:
        return {}
    if mode == "raw":
        return {"username": username[:150]}
    if mode == "hash":
        return {"username_hash": hash_secret("audit-login:" + username.strip().lower())}
    return {}


def audit_identifier(field: str, value: str) -> dict[str, object]:
    """감사 `meta` 의 외부 식별자 칸 — 아이디 칸과 같이 `LOGIN_ID_IN_AUDIT` 을 따른다: `raw` 는
    `{field: 원문}`, `hash` 는 `{field_hash: 해시}`(같은 값은 같은 해시), 그 밖엔 없음."""
    try:
        mode = login_id_in_audit()
    except ImproperlyConfigured:
        return {}
    if mode == "raw":
        return {field: value[:255]}
    if mode == "hash":
        return {f"{field}_hash": hash_secret(f"audit-{field}:" + value)}
    return {}


def _failed(username: str, reason: str) -> InvalidCredentials:
    LoginFailure.objects.create(key=_lock_key(username), at=now())
    return refuse(
        InvalidCredentials("아이디 또는 비밀번호가 맞지 않다"),
        "auth.login.failed",
        reason,
        meta=_audit_meta(username),
    )


def _check_lock(username: str) -> None:
    conf = auth_settings()
    since = now() - timedelta(seconds=conf.lock_window)
    failures = LoginFailure.objects.filter(key=_lock_key(username), at__gt=since).count()
    if failures >= conf.lock_failures:
        raise refuse(
            LoginLocked("실패가 많아 잠시 로그인할 수 없다"),
            "auth.login.failed",
            "locked",
            meta=_audit_meta(username),
        )


def complete_login(
    request: HttpRequest,
    user: AbstractBaseUser,
    username: str | None = None,
    method: str = "password",
    id_token: str = "",
) -> None:
    """로그인을 끝낸다 — 세션 ID 재발급·최근 인증·`auth.login.succeeded`. 소셜도 이 길.

    `login()` 은 같은 사람이면 세션 데이터를 이어 가므로, 로그인 방법과 ID 토큰은 로그인 뒤에 늘 이
    로그인의 것으로 덮거나 지운다(옛 토큰이 남지 않는다)."""
    if username is not None:
        LoginFailure.objects.filter(key=_lock_key(username)).delete()
    request.session.pop(_PENDING, None)
    django_auth.login(request, user, backend="django.contrib.auth.backends.ModelBackend")
    request.session[METHOD] = method
    if id_token:
        request.session[ID_TOKEN] = id_token
    else:
        request.session.pop(ID_TOKEN, None)
    mark_recent_auth(request)
    record_change(
        "auth.login.succeeded",
        target_type="user",
        target_id=user.pk,
        changes={},
        meta={"method": method},
        tenant_id=None,
    )


def _totp_device(user: AbstractBaseUser) -> TotpDevice | None:
    return TotpDevice.objects.filter(user_id=user.pk, confirmed=True).first()


def login_password(request: HttpRequest, username: str, password: str) -> LoginStep:
    """비밀번호 단계. TOTP 가 켜진 사용자는 세션에 대기 표시만 남기고 `totp_required`."""
    _check_lock(username)
    user = django_auth.authenticate(request, username=username, password=password)
    if user is None:
        raise _failed(username, "bad_password")
    return begin_login(request, user, username)


def begin_login(
    request: HttpRequest,
    user: AbstractBaseUser,
    username: str | None = None,
    method: str = "password",
    id_token: str = "",
) -> LoginStep:
    """첫 요소(비밀번호·소셜)를 통과한 사용자. TOTP 가 켜졌으면 세션에 대기 표시만 남긴다 —
    ID 토큰은 이 대기 표시 안에만 두고(로그인이 끝난 세션이 아니다), 둘째 단계가 끝나면 옮긴다."""
    if _totp_device(user) is not None:
        request.session[_PENDING] = {
            "user": str(user.pk),
            "username": username or user.get_username(),
            "method": method,
            "at": _ts(),
            **({"id_token": id_token} if id_token else {}),
        }
        return "totp_required"
    complete_login(request, user, username, method, id_token)
    return "ok"


def _expired(pending: object) -> bool:
    if not isinstance(pending, dict):
        return True
    at = pending.get("at")
    return not isinstance(at, int | float) or _ts() - at > auth_settings().totp_pending_ttl


def discard_expired_pending(request: HttpRequest) -> None:
    """지난 TOTP 대기 표시를(ID 토큰이 들어 있을 수 있다) 새 로그인 시도가 시작될 때 버린다."""
    pending = request.session.get(_PENDING)
    if pending is not None and _expired(pending):
        request.session.pop(_PENDING, None)


def login_totp(request: HttpRequest, code: str) -> None:
    pending = request.session.get(_PENDING)
    if not isinstance(pending, dict):
        raise InvalidCredentials("비밀번호 단계를 먼저 거친다")
    username = str(pending["username"])
    if _expired(pending):
        request.session.pop(_PENDING, None)
        raise InvalidCredentials("비밀번호 단계를 먼저 거친다")
    _check_lock(username)
    user = get_user_model()._default_manager.filter(pk=pending["user"], is_active=True).first()
    if user is None or not _use_totp(user, code):
        raise _failed(username, "bad_totp")
    complete_login(
        request,
        user,
        username,
        str(pending.get("method", "password")),
        str(pending.get("id_token", "")),
    )


def _use_totp(user: AbstractBaseUser, code: str) -> bool:
    with transaction.atomic():
        device = TotpDevice.objects.select_for_update().filter(user_id=user.pk).first()
        if device is None or not device.confirmed:
            return False
        step = match_step(decrypt(device.secret_encrypted).decode(), code, now(), device.last_step)
        if step is None:
            return False
        device.last_step = step
        device.save(update_fields=["last_step"])
        return True


def signed_in_user(request: HttpRequest) -> AbstractBaseUser:
    user = request.user
    if not user.is_authenticated:
        raise Unauthenticated("로그인이 필요하다")
    return user


def logout(request: HttpRequest) -> str | None:
    """앱 세션을 지우고(늘 먼저 — 아래가 어떻게 되든 끝난다), 제공자 로그아웃 주소 또는 `None` 을
    돌려준다. 주소가 있으면 앱이 사용자를 거기로 보낸다(`auth.md` 「로그아웃과 제공자 세션」).

    돌려주는 주소에는 ID 토큰이 든다 — 로그·감사·오류에 적지 않는다."""
    user = getattr(request, "user", None)
    user_pk = user.pk if user is not None and user.is_authenticated else None
    method = str(request.session.get(METHOD, ""))
    token = str(request.session.get(ID_TOKEN, ""))
    django_auth.logout(request)  # 세션을 지우고 새 빈 세션
    if user_pk is None:
        return None
    return end_session.provider_logout_url(user_pk, method, token)


# 최근 인증 ----------------------------------------------------------------------


def _ts() -> float:
    return now().timestamp()


def mark_recent_auth(request: HttpRequest) -> None:
    request.session[AUTH_AT] = _ts()


def has_recent_auth(request: HttpRequest) -> bool:
    at = request.session.get(AUTH_AT)
    return isinstance(at, int | float) and 0 <= _ts() - at <= auth_settings().recent_auth


def require_recent_auth(request: HttpRequest) -> None:
    """민감 동작(계정 연결·해제·비밀번호 변경·TOTP 끄기) 앞에.

    최근 인증이 없으면 401 `reauth_required`.
    """
    if not has_recent_auth(request):
        raise ReauthRequired("최근 인증이 필요하다 — 다시 인증한다")


def reauthenticate(request: HttpRequest, password: str, code: str | None) -> None:
    user = signed_in_user(request)
    username = user.get_username()
    _check_lock(username)
    if not user.check_password(password):
        raise _failed(username, "bad_password")
    if _totp_device(user) is not None and (code is None or not _use_totp(user, code)):
        raise _failed(username, "bad_totp")
    mark_recent_auth(request)


# 비밀번호 ------------------------------------------------------------------------


def _set_password(user: AbstractBaseUser, password: str) -> None:
    try:
        validate_password(password, user)
    except ValidationError as error:
        raise InvalidArgs(
            "비밀번호가 규칙에 맞지 않다", fields={"password": [str(m) for m in error.messages]}
        ) from error
    user.set_password(password)
    user.save(update_fields=["password"])
    password_changed.send(sender=type(user), user=user)


def change_password(request: HttpRequest, password: str) -> None:
    """로그인한 사용자의 비밀번호 변경. 최근 인증 필요, 지금 세션만 남고 다른 세션은 끊긴다."""
    require_recent_auth(request)
    user = signed_in_user(request)
    _set_password(user, password)
    django_auth.update_session_auth_hash(request, user)
    record_change("auth.password.changed", target_type="user", target_id=user.pk, changes={})


def request_password_reset(email: str) -> None:
    """재설정 메일. 계정이 있든 없든 호출자는 같은 응답을 낸다(여기서는 조용히 끝난다)."""
    conf = auth_settings()
    users = get_user_model()._default_manager.filter(email__iexact=email.strip(), is_active=True)
    for user in users:
        token = new_secret()
        PasswordResetToken.objects.create(
            user=user,
            token_hash=hash_secret("reset:" + token),
            expires_at=now() + timedelta(seconds=conf.reset_ttl),
        )
        link = f"{conf.reset_url}?token={token}"
        minutes = conf.reset_ttl // 60
        send_mail(
            "비밀번호 재설정",
            f"아래 링크에서 {minutes}분 안에 새 비밀번호를 정한다.\n\n{link}\n",
            None,
            [getattr(user, "email", "")],
        )


def confirm_password_reset(token: str, password: str) -> None:
    """링크 토큰(30분·1회)으로 새 비밀번호. 그 사용자의 모든 세션·리프레시 패밀리가 끊긴다."""
    with transaction.atomic():
        row = (
            PasswordResetToken.objects.select_for_update()
            .filter(token_hash=hash_secret("reset:" + token), used_at__isnull=True)
            .select_related("user")
            .first()
        )
        if row is None or row.expires_at <= now() or not row.user.is_active:
            raise InvalidResetToken("링크가 틀렸거나 지났다")
        _set_password(row.user, password)
        row.used_at = now()
        row.save(update_fields=["used_at"])
        PasswordResetToken.objects.filter(user=row.user, used_at__isnull=True).update(used_at=now())
        record_change("auth.password.reset", target_type="user", target_id=row.user.pk, changes={})


# TOTP 켜기·끄기 -------------------------------------------------------------------


def totp_setup(request: HttpRequest) -> dict[str, str]:
    """새 공유 비밀(확인 전). 최근 인증 필요. 확인(`totp_confirm`)해야 로그인에 쓰인다.

    확인된 기기를 덮으면 그 순간 TOTP 가 꺼지므로 `auth.totp.disabled`(reason=reset)로 남긴다.
    """
    require_recent_auth(request)
    user = signed_in_user(request)
    secret = new_totp_secret()
    with transaction.atomic():
        old = TotpDevice.objects.select_for_update().filter(user_id=user.pk).first()
        was_confirmed = old is not None and old.confirmed
        TotpDevice.objects.update_or_create(
            user_id=user.pk,
            defaults={
                "secret_encrypted": encrypt(secret.encode()),
                "confirmed": False,
                "last_step": -1,
            },
        )
        if was_confirmed:
            record_change(
                "auth.totp.disabled",
                target_type="user",
                target_id=user.pk,
                changes={},
                meta={"reason": "reset"},
            )
    uri = provisioning_uri(secret, user.get_username(), auth_settings().totp_issuer)
    return {"secret": secret, "uri": uri}


def totp_confirm(request: HttpRequest, code: str) -> None:
    user = signed_in_user(request)
    with transaction.atomic():
        device = TotpDevice.objects.select_for_update().filter(user_id=user.pk).first()
        secret = None if device is None else decrypt(device.secret_encrypted).decode()
        step = None if secret is None else match_step(secret, code, now(), device.last_step)  # type: ignore[union-attr]
        if device is None or step is None:
            raise InvalidArgs("코드가 맞지 않다", fields={"code": ["invalid"]})
        device.confirmed, device.last_step = True, step
        device.save(update_fields=["confirmed", "last_step"])
    record_change("auth.totp.enabled", target_type="user", target_id=user.pk, changes={})


def totp_disable(request: HttpRequest) -> None:
    require_recent_auth(request)
    user = signed_in_user(request)
    TotpDevice.objects.filter(user_id=user.pk).delete()
    record_change("auth.totp.disabled", target_type="user", target_id=user.pk, changes={})
