"""`SANDCORP_KIT["AUTH"]` 읽기(spec/modules/auth.md 「설정」). 부를 때마다 읽는다."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import cast

from django.core.exceptions import ImproperlyConfigured

from sandcorp_kit.core.conf import kit_settings

SESSION = "session"
AUTHORIZATION_SERVER = "authorization_server"
RESOURCE_SERVER = "resource_server"
MODES = frozenset({SESSION, AUTHORIZATION_SERVER, RESOURCE_SERVER})
DEFAULT_MODES = (SESSION,)

# CIMD 클라이언트 행 상한 기본값(`AUTH.CIMD_MAX_CLIENTS`).
CIMD_MAX_CLIENTS = 1000


@dataclass(frozen=True, slots=True)
class AuthSettings:
    """`SANDCORP_KIT["AUTH"]` 의 읽기 입구 — 다른 모듈은 `auth_settings()` 의 필드로만 읽는다.

    `object` 인 필드는 설정 원본이다(목록·경로·호출 확장점). 모양 검사는 쓰는 쪽(`modes()`·
    `protected_paths()`·`issuer_url()`·시스템 점검)이 한다.
    """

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
    # 로그인 실패·잠금 감사에 입력한 아이디를 어떻게 남기나: raw · hash · omit.
    login_id_in_audit: str = "raw"
    # 리프레시 회전 직후 재전송을 같은 후속 토큰으로 받아 주는 유예(초). 0 이면 곧바로 재사용.
    refresh_reuse_grace: object = 0
    modes: object = DEFAULT_MODES
    protected_paths: object = None
    issuer: object = None
    resources: object = ()
    scopes: object = ()
    trusted_issuers: object = ()
    providers: object = None
    # 확장 지점 — `모듈.경로` 문자열.
    on_first_federated_login: object = None
    # 사람 연합 토큰의 요청마다 판정 `(access) -> bool`.
    allow_federated_user: object = None
    # Bearer 401 의 사유를 받는 훅 `(request, reason)` — 응답은 바꾸지 못한다.
    on_bearer_rejected: object = None
    on_first_social_login: object = None
    # 소셜 로그인마다 부르는 판정 `(profile) -> bool`.
    allow_social_login: object = None
    extra_claims: object = None
    login_url: object = ""
    consent_template: object = "kit_auth/consent.html"
    cimd: object = False
    cimd_allow: object = None
    cimd_max_clients: object = CIMD_MAX_CLIENTS
    cimd_scopes: object = ()


LOGIN_ID_IN_AUDIT_MODES = ("raw", "hash", "omit")

_FIELDS = {
    "LOCK_FAILURES": "lock_failures",
    "LOCK_WINDOW": "lock_window",
    "RESET_TTL": "reset_ttl",
    "RECENT_AUTH": "recent_auth",
    "TOTP_PENDING_TTL": "totp_pending_ttl",
    "TOTP_ISSUER": "totp_issuer",
    "RESET_URL": "reset_url",
    "KEY_ENCRYPTION_KEY": "key_encryption_key",
    "LOGIN_ID_IN_AUDIT": "login_id_in_audit",
    "REFRESH_REUSE_GRACE": "refresh_reuse_grace",
    "MODES": "modes",
    "PROTECTED_PATHS": "protected_paths",
    "ISSUER": "issuer",
    "RESOURCES": "resources",
    "SCOPES": "scopes",
    "TRUSTED_ISSUERS": "trusted_issuers",
    "PROVIDERS": "providers",
    "ON_FIRST_FEDERATED_LOGIN": "on_first_federated_login",
    "ALLOW_FEDERATED_USER": "allow_federated_user",
    "ON_BEARER_REJECTED": "on_bearer_rejected",
    "ON_FIRST_SOCIAL_LOGIN": "on_first_social_login",
    "ALLOW_SOCIAL_LOGIN": "allow_social_login",
    "EXTRA_CLAIMS": "extra_claims",
    "LOGIN_URL": "login_url",
    "CONSENT_TEMPLATE": "consent_template",
    "CIMD": "cimd",
    "CIMD_ALLOW": "cimd_allow",
    "CIMD_MAX_CLIENTS": "cimd_max_clients",
    "CIMD_SCOPES": "cimd_scopes",
}


def auth_section() -> Mapping[str, object]:
    value = kit_settings().get("AUTH", {})
    if not isinstance(value, Mapping):
        raise ImproperlyConfigured("SANDCORP_KIT['AUTH'] 는 dict 여야 한다")
    return cast(Mapping[str, object], value)


def modes() -> frozenset[str]:
    """켜진 모드. `session`=세션 로그인 HTTP, `authorization_server`=인가 서버,
    `resource_server`=외부 issuer(`TRUSTED_ISSUERS`) 토큰 검증. 잘못된 값은 설정 오류."""
    value = auth_settings().modes
    if isinstance(value, str) or not isinstance(value, Sequence):
        raise ImproperlyConfigured("SANDCORP_KIT['AUTH']['MODES'] 는 목록이어야 한다")
    unknown = sorted(str(v) for v in value if v not in MODES)
    if unknown:
        raise ImproperlyConfigured(f"SANDCORP_KIT['AUTH']['MODES'] 에 모르는 값: {unknown}")
    return frozenset(cast(Sequence[str], value))


def login_id_in_audit() -> str:
    """`LOGIN_ID_IN_AUDIT`(기본 `raw`). 모르는 값은 설정 오류 — 기동 때 검사가 잡는다."""
    value = auth_settings().login_id_in_audit
    if value not in LOGIN_ID_IN_AUDIT_MODES:
        raise ImproperlyConfigured(
            f"SANDCORP_KIT['AUTH']['LOGIN_ID_IN_AUDIT'] 는 {'·'.join(LOGIN_ID_IN_AUDIT_MODES)}"
            f" 중 하나: {value!r}"
        )
    return str(value)


REFRESH_REUSE_GRACE_MAX = 300


def refresh_reuse_grace() -> int:
    """`REFRESH_REUSE_GRACE`(초, 기본 0 — 유예 없음). 0~300 의 정수가 아니면 설정 오류."""
    value = auth_settings().refresh_reuse_grace
    if (
        not isinstance(value, int)
        or isinstance(value, bool)
        or not 0 <= value <= REFRESH_REUSE_GRACE_MAX
    ):
        raise ImproperlyConfigured(
            f"SANDCORP_KIT['AUTH']['REFRESH_REUSE_GRACE'] 는 0~{REFRESH_REUSE_GRACE_MAX} 초의"
            f" 정수: {value!r}"
        )
    return value


def auth_settings() -> AuthSettings:
    section = auth_section()
    values = {attr: section[key] for key, attr in _FIELDS.items() if key in section}
    return AuthSettings(**values)  # type: ignore[arg-type]


def protected_paths() -> tuple[str, ...]:
    """`AUTH["PROTECTED_PATHS"]` — Bearer 를 검증할 경로 접두. 없거나 비어 있으면 빈 튜플
    (= 전 경로).

    접두는 `/` 로 시작하는 문자열 목록이다. 문자열 하나·`/` 로 시작하지 않는 값은 설정 오류."""
    value = auth_settings().protected_paths
    if value is None:
        return ()
    if isinstance(value, str) or not isinstance(value, Sequence):
        raise ImproperlyConfigured(
            "SANDCORP_KIT['AUTH']['PROTECTED_PATHS'] 는 접두 목록이어야 한다"
        )
    bad = [v for v in value if not isinstance(v, str) or not v.startswith("/")]
    if bad:
        raise ImproperlyConfigured(
            f"SANDCORP_KIT['AUTH']['PROTECTED_PATHS'] 는 '/' 로 시작하는 접두여야 한다: {bad!r}"
        )
    return tuple(cast(Sequence[str], value))


def path_is_protected(path: str, prefixes: Sequence[str]) -> bool:
    """`path` 가 접두의 경로 경계에 맞나(`/api` 는 `/api/x` 에 맞고 `/apiary` 에는 안 맞는다)."""
    return any(
        (root := prefix.rstrip("/")) == "" or path == root or path.startswith(root + "/")
        for prefix in prefixes
    )


def bearer_applies(path: str) -> bool:
    """이 경로에서 Bearer 를 읽는가. 설정이 없으면 전 경로(지금 동작)."""
    prefixes = protected_paths()
    return not prefixes or path_is_protected(path, prefixes)
