"""`SANDCORP_KIT["AUTH"]` 읽기(spec/modules/auth.md 「설정」). 부를 때마다 읽는다."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import cast

from django.core.exceptions import ImproperlyConfigured

from sandcorp_kit.core.conf import kit_settings


@dataclass(frozen=True, slots=True)
class AuthSettings:
    lock_failures: int = 5
    lock_window: int = 15 * 60
    reset_ttl: int = 30 * 60
    recent_auth: int = 10 * 60
    totp_pending_ttl: int = 5 * 60
    totp_issuer: str = "sandcorp-kit"
    # 재설정 메일 링크의 바탕 주소. 토큰은 `?token=` 으로 붙는다.
    reset_url: str = ""
    # 서명 개인키·TOTP 비밀을 암호화하는 키(아무 길이 문자열). 쓸 때 없으면 설정 오류.
    key_encryption_key: str = ""


_FIELDS = {
    "LOCK_FAILURES": "lock_failures",
    "LOCK_WINDOW": "lock_window",
    "RESET_TTL": "reset_ttl",
    "RECENT_AUTH": "recent_auth",
    "TOTP_PENDING_TTL": "totp_pending_ttl",
    "TOTP_ISSUER": "totp_issuer",
    "RESET_URL": "reset_url",
    "KEY_ENCRYPTION_KEY": "key_encryption_key",
}


def auth_section() -> Mapping[str, object]:
    value = kit_settings().get("AUTH", {})
    if not isinstance(value, Mapping):
        raise ImproperlyConfigured("SANDCORP_KIT['AUTH'] 는 dict 여야 한다")
    return cast(Mapping[str, object], value)


SESSION = "session"
AUTHORIZATION_SERVER = "authorization_server"
RESOURCE_SERVER = "resource_server"
MODES = frozenset({SESSION, AUTHORIZATION_SERVER, RESOURCE_SERVER})
DEFAULT_MODES = (SESSION,)


def modes() -> frozenset[str]:
    """켜진 모드. `session`=세션 로그인 HTTP, `authorization_server`=인가 서버,
    `resource_server`=외부 issuer(`TRUSTED_ISSUERS`) 토큰 검증. 잘못된 값은 설정 오류."""
    value = auth_section().get("MODES", DEFAULT_MODES)
    if isinstance(value, str) or not isinstance(value, Sequence):
        raise ImproperlyConfigured("SANDCORP_KIT['AUTH']['MODES'] 는 목록이어야 한다")
    unknown = sorted(str(v) for v in value if v not in MODES)
    if unknown:
        raise ImproperlyConfigured(f"SANDCORP_KIT['AUTH']['MODES'] 에 모르는 값: {unknown}")
    return frozenset(cast(Sequence[str], value))


def auth_settings() -> AuthSettings:
    section = auth_section()
    values = {attr: section[key] for key, attr in _FIELDS.items() if key in section}
    return AuthSettings(**values)  # type: ignore[arg-type]
