"""시스템 검사 — 세션 쿠키(`Secure`·`HttpOnly`·`SameSite=Lax`)·CSRF 미들웨어, `MODES`."""

from __future__ import annotations

import urllib.parse
from collections.abc import Mapping, Sequence
from typing import cast

from django.apps import AppConfig
from django.conf import settings
from django.core.checks import CheckMessage, Error, Tags, Warning, register
from django.core.exceptions import ImproperlyConfigured
from django.utils.module_loading import import_string

from sandcorp_kit.auth.conf import (
    AUTHORIZATION_SERVER,
    RESOURCE_SERVER,
    auth_settings,
    login_id_in_audit,
    modes,
    path_is_protected,
    protected_paths,
    refresh_reuse_grace,
)
from sandcorp_kit.auth.end_session import enabled_providers, usable_https
from sandcorp_kit.auth.tokens import (
    parse_check_nbf,
    parse_cimd_scopes,
    parse_local_scopes,
    parse_scope_map,
    parse_scopes_supported,
    parse_typ,
)
from sandcorp_kit.core.conf import kit_settings

_CSRF = "django.middleware.csrf.CsrfViewMiddleware"
_BOUNDARY = "sandcorp_kit.auth.middleware.CredentialBoundary"


@register(Tags.security, deploy=True)
def check_session_cookie_secure(
    app_configs: Sequence[AppConfig] | None = None, **_: object
) -> list[CheckMessage]:
    """W001 — 배포 점검(`check --deploy`)에서만. HTTP 로 개발하는 앱이 일반 `check` 에서 매번
    같은 억제를 달지 않게 한다."""
    if settings.SESSION_COOKIE_SECURE:
        return []
    return [Warning("SESSION_COOKIE_SECURE 가 꺼져 있다", id="kit_auth.W001")]


@register(Tags.security)
def check_session_cookies(
    app_configs: Sequence[AppConfig] | None = None, **_: object
) -> list[CheckMessage]:
    found: list[CheckMessage] = []
    if not settings.SESSION_COOKIE_HTTPONLY:
        found.append(Warning("SESSION_COOKIE_HTTPONLY 가 꺼져 있다", id="kit_auth.W002"))
    if settings.SESSION_COOKIE_SAMESITE not in ("Lax", "Strict"):
        found.append(Warning("SESSION_COOKIE_SAMESITE 는 Lax 여야 한다", id="kit_auth.W003"))
    middleware = list(settings.MIDDLEWARE)
    if _CSRF not in middleware:
        found.append(Warning("CsrfViewMiddleware 가 없다", id="kit_auth.W004"))
    elif _BOUNDARY not in middleware or middleware.index(_BOUNDARY) > middleware.index(_CSRF):
        found.append(Warning(f"{_BOUNDARY} 를 CSRF 미들웨어 앞에 둔다", id="kit_auth.W005"))
    return found


@register()
def check_modes(app_configs: Sequence[AppConfig] | None = None, **_: object) -> list[CheckMessage]:
    """`MODES` 값(spec/modules/auth.md 「설정」)과, 꺼진 모드에만 쓰이는 설정."""
    try:
        on = modes()
    except ImproperlyConfigured as exc:
        return [Error(str(exc), id="kit_auth.E001")]
    if auth_settings().trusted_issuers and RESOURCE_SERVER not in on:
        msg = "TRUSTED_ISSUERS 가 있지만 MODES 에 resource_server 가 없어 쓰이지 않는다"
        return [Warning(msg, id="kit_auth.W006")]
    return []


@register()
def check_scope_maps(
    app_configs: Sequence[AppConfig] | None = None, **_: object
) -> list[CheckMessage]:
    """`TRUSTED_ISSUERS[i]["scope_map"]` 의 값은 스코프 패턴이어야 한다(키는 발급자 마음)."""
    issuers = auth_settings().trusted_issuers or []
    if not isinstance(issuers, Sequence) or isinstance(issuers, str):
        return []
    found: list[CheckMessage] = []
    for index, entry in enumerate(issuers):
        if not isinstance(entry, Mapping):
            continue
        try:
            parse_scope_map(entry.get("scope_map"))
        except ImproperlyConfigured as exc:
            found.append(Error(f"TRUSTED_ISSUERS[{index}]: {exc}", id="kit_auth.E004"))
    return found


@register()
def check_issuer_check_nbf(
    app_configs: Sequence[AppConfig] | None = None, **_: object
) -> list[CheckMessage]:
    """`TRUSTED_ISSUERS[i]["check_nbf"]` 는 불리언이다(E008)."""
    issuers = auth_settings().trusted_issuers or []
    if not isinstance(issuers, Sequence) or isinstance(issuers, str):
        return []
    found: list[CheckMessage] = []
    for index, entry in enumerate(issuers):
        if not isinstance(entry, Mapping):
            continue
        try:
            parse_check_nbf(entry.get("check_nbf"))
        except ImproperlyConfigured as exc:
            found.append(Error(f"TRUSTED_ISSUERS[{index}]: {exc}", id="kit_auth.E008"))
    return found


@register()
def check_issuer_typ(
    app_configs: Sequence[AppConfig] | None = None, **_: object
) -> list[CheckMessage]:
    """`TRUSTED_ISSUERS[i]["typ"]` 는 문자열 또는 비어 있지 않은 문자열 목록이다(E007)."""
    issuers = auth_settings().trusted_issuers or []
    if not isinstance(issuers, Sequence) or isinstance(issuers, str):
        return []
    found: list[CheckMessage] = []
    for index, entry in enumerate(issuers):
        if not isinstance(entry, Mapping):
            continue
        try:
            parse_typ(entry.get("typ"))
        except ImproperlyConfigured as exc:
            found.append(Error(f"TRUSTED_ISSUERS[{index}]: {exc}", id="kit_auth.E007"))
    return found


def _issuer_audiences() -> list[str]:
    """믿는 발급자의 `audience` 중 절대 URI 인 것 — 경로가 없는 식별자는 경로로 풀 수 없어 뺀다.
    `resource_server` 모드가 꺼져 있으면 쓰이지 않는 설정이라(W006) 보지 않는다."""
    try:
        if RESOURCE_SERVER not in modes():
            return []
    except ImproperlyConfigured:
        return []  # E001 이 따로 낸다
    issuers = auth_settings().trusted_issuers or []
    if not isinstance(issuers, Sequence) or isinstance(issuers, str):
        return []
    found: list[str] = []
    for entry in issuers:
        audience = entry.get("audience") if isinstance(entry, Mapping) else None
        if isinstance(audience, str) and urllib.parse.urlsplit(audience).netloc:
            found.append(audience)
    return found


@register()
def check_protected_paths(
    app_configs: Sequence[AppConfig] | None = None, **_: object
) -> list[CheckMessage]:
    """`AUTH["PROTECTED_PATHS"]` 는 `/` 로 시작하는 접두 목록(E003). 자원(`RESOURCES`·MCP
    `RESOURCE`)과 `TRUSTED_ISSUERS[i].audience`(절대 URI 일 때)의 경로가 접두 밖이면 그 자원은
    Bearer 를 받지 못한다(W007)."""
    try:
        prefixes = protected_paths()
    except ImproperlyConfigured as exc:
        return [Error(str(exc), id="kit_auth.E003")]
    if not prefixes:
        return []
    resources = list(cast(Sequence[str], auth_settings().resources or []))
    mcp = kit_settings().get("MCP")
    if isinstance(mcp, Mapping) and mcp.get("RESOURCE"):
        resources.append(str(mcp["RESOURCE"]))
    resources.extend(_issuer_audiences())
    found: list[CheckMessage] = []
    for uri in sorted(set(resources)):
        path = urllib.parse.urlsplit(uri).path or "/"
        if not path_is_protected(path, prefixes):
            msg = f"자원 {uri} 의 경로가 PROTECTED_PATHS 밖이라 그 자원은 Bearer 를 받지 못한다"
            found.append(Warning(msg, id="kit_auth.W007"))
    return found


@register()
def check_login_id_in_audit(
    app_configs: Sequence[AppConfig] | None = None, **_: object
) -> list[CheckMessage]:
    """`LOGIN_ID_IN_AUDIT` 값(spec/modules/auth.md 「설정」). 모르는 값은 기동 때 오류다."""
    try:
        login_id_in_audit()
    except ImproperlyConfigured as exc:
        return [Error(str(exc), id="kit_auth.E002")]
    return []


@register()
def check_on_bearer_rejected(
    app_configs: Sequence[AppConfig] | None = None, **_: object
) -> list[CheckMessage]:
    """`AUTH["ON_BEARER_REJECTED"]` 는 불러올 수 있는 `모듈.함수` 경로다(E005). 못 불러오면 훅은
    요청마다 조용히 실패한다(응답은 그대로) — 기동 때 잡는다."""
    path = auth_settings().on_bearer_rejected
    if not path:
        return []
    try:
        hook = import_string(str(path))
    except ImportError:
        hook = None
    if not callable(hook):
        msg = f"SANDCORP_KIT['AUTH']['ON_BEARER_REJECTED'] 를 함수로 불러올 수 없다: {path!r}"
        return [Error(msg, id="kit_auth.E005")]
    return []


@register()
def check_refresh_reuse_grace(
    app_configs: Sequence[AppConfig] | None = None, **_: object
) -> list[CheckMessage]:
    """`AUTH["REFRESH_REUSE_GRACE"]` 는 0~300 초의 정수다(E006)."""
    try:
        refresh_reuse_grace()
    except ImproperlyConfigured as exc:
        return [Error(str(exc), id="kit_auth.E006")]
    return []


@register()
def check_allow_social_login(
    app_configs: Sequence[AppConfig] | None = None, **_: object
) -> list[CheckMessage]:
    """`AUTH["ALLOW_SOCIAL_LOGIN"]` 는 불러올 수 있는 `모듈.함수` 경로다(E009). 못 불러오면
    로그인이 요청마다 실패한다 — 기동 때 잡는다."""
    path = auth_settings().allow_social_login
    if not path:
        return []
    try:
        hook = import_string(str(path))
    except ImportError:
        hook = None
    if not callable(hook):
        msg = f"SANDCORP_KIT['AUTH']['ALLOW_SOCIAL_LOGIN'] 를 함수로 불러올 수 없다: {path!r}"
        return [Error(msg, id="kit_auth.E009")]
    return []


@register()
def check_oidc_providers(
    app_configs: Sequence[AppConfig] | None = None, **_: object
) -> list[CheckMessage]:
    """`AUTH["PROVIDERS"][이름]` 의 `type: "oidc"` 설정(E010): 프리셋 이름이 아니고, `issuer` 는
    https 주소, `id_token_alg` 는 허용 목록(RS256·EdDSA), `scope` 에 `openid`, 적었다면
    `post_logout_redirect_uri` 는 절대 https 주소."""
    from sandcorp_kit.auth.social import OIDC_ID_TOKEN_ALGS, PRESETS

    providers = auth_settings().providers
    if not isinstance(providers, Mapping):
        return []
    found: list[CheckMessage] = []
    for name, config in providers.items():
        if not isinstance(config, Mapping) or "type" not in config:
            continue
        problems = []
        if config.get("type") != "oidc" or name in PRESETS:
            problems.append("type 은 프리셋이 아닌 이름의 'oidc' 만")
        issuer = config.get("issuer")
        if not isinstance(issuer, str) or not issuer.startswith("https://"):
            problems.append("issuer 는 https 주소")
        alg = config.get("id_token_alg")
        if alg not in (None, "", *OIDC_ID_TOKEN_ALGS):  # `None`·`""` 은 비움
            problems.append(f"id_token_alg 는 {'·'.join(OIDC_ID_TOKEN_ALGS)} 중 하나")
        scope = config.get("scope", "openid")
        if not isinstance(scope, str) or "openid" not in scope.split():
            problems.append("scope 에 openid")
        back = config.get("post_logout_redirect_uri")
        if back not in (None, "") and not usable_https(back):  # `None`·`""` 은 안 적음
            problems.append(
                "post_logout_redirect_uri 는 절대 https 주소(개발은 OUTBOUND.ALLOW 출처만 http)"
            )
        if problems:
            msg = f"AUTH['PROVIDERS'][{name!r}]: {', '.join(problems)} 여야 한다"
            found.append(Error(msg, id="kit_auth.E010"))
    return found


@register()
def check_issuer_scopes_supported(
    app_configs: Sequence[AppConfig] | None = None, **_: object
) -> list[CheckMessage]:
    """`TRUSTED_ISSUERS[i]["scopes_supported"]` 는 RFC 6750 스코프 이름 목록이다(E011)."""
    issuers = auth_settings().trusted_issuers or []
    if not isinstance(issuers, Sequence) or isinstance(issuers, str):
        return []
    found: list[CheckMessage] = []
    for index, entry in enumerate(issuers):
        if not isinstance(entry, Mapping):
            continue
        try:
            parse_scopes_supported(entry.get("scopes_supported"))
        except ImproperlyConfigured as exc:
            found.append(Error(f"TRUSTED_ISSUERS[{index}]: {exc}", id="kit_auth.E011"))
    return found


@register()
def check_local_scopes(
    app_configs: Sequence[AppConfig] | None = None, **_: object
) -> list[CheckMessage]:
    """`AUTH["SCOPES"]` 는 RFC 6750 스코프 이름 목록이다(E013). 자원 메타데이터·401 `scope=`·인가
    서버 메타데이터가 이 값을 싣는다."""
    try:
        parse_local_scopes(auth_settings().scopes)
    except ImproperlyConfigured as exc:
        return [Error(str(exc), id="kit_auth.E013")]
    return []


@register()
def check_cimd_scopes(
    app_configs: Sequence[AppConfig] | None = None, **_: object
) -> list[CheckMessage]:
    """`AUTH["CIMD_SCOPES"]` 는 스코프 패턴(`<자원>.<동작>`·`<자원>.*`·`*`) 또는 `openid` 의
    목록이다(E014)."""
    try:
        parse_cimd_scopes(auth_settings().cimd_scopes)
    except ImproperlyConfigured as exc:
        return [Error(str(exc), id="kit_auth.E014")]
    return []


@register()
def check_cimd_without_scopes(
    app_configs: Sequence[AppConfig] | None = None, **_: object
) -> list[CheckMessage]:
    """CIMD 를 켰는데 `AUTH["SCOPES"]` 가 비면 경고(W008) — 보호 자원 메타데이터·401 이 청할
    스코프를 알리지 않아 클라이언트가 `scope` 없이 청하고 `invalid_scope` 로 끝난다."""
    conf = auth_settings()
    try:
        on = modes()
    except ImproperlyConfigured:
        return []  # E001 이 따로 낸다
    if not conf.cimd or conf.scopes or AUTHORIZATION_SERVER not in on:
        return []
    msg = (
        "CIMD 가 켜졌는데 SANDCORP_KIT['AUTH']['SCOPES'] 가 비어 있다 — 청할 스코프를 알리지 않아 "
        "CIMD 클라이언트의 로그인이 invalid_scope 로 끝날 수 있다"
    )
    return [Warning(msg, id="kit_auth.W008")]


@register()
def check_allow_federated_user(
    app_configs: Sequence[AppConfig] | None = None, **_: object
) -> list[CheckMessage]:
    """`AUTH["ALLOW_FEDERATED_USER"]` 는 불러올 수 있는 `모듈.함수` 경로다(E012). 못 불러오면
    외부 발급자의 사람 토큰이 모두 거부된다 — 기동 때 잡는다."""
    path = auth_settings().allow_federated_user
    if not path:
        return []
    try:
        hook = import_string(str(path))
    except ImportError:
        hook = None
    if not callable(hook):
        msg = f"SANDCORP_KIT['AUTH']['ALLOW_FEDERATED_USER'] 를 함수로 불러올 수 없다: {path!r}"
        return [Error(msg, id="kit_auth.E012")]
    return []


_COOKIE_ENGINE = "django.contrib.sessions.backends.signed_cookies"


@register()
def check_end_session_engine(
    app_configs: Sequence[AppConfig] | None = None, **_: object
) -> list[CheckMessage]:
    """제공자 로그아웃(`post_logout_redirect_uri`)을 켠 앱이 세션을 통째로 쿠키에 담는 엔진
    (`signed_cookies`)을 쓰면 ID 토큰이 브라우저로 나간다(E015)."""
    if settings.SESSION_ENGINE != _COOKIE_ENGINE or not enabled_providers():
        return []
    msg = (
        "AUTH['PROVIDERS'] 에 post_logout_redirect_uri 를 적었는데 SESSION_ENGINE 이 세션을 쿠키에 "
        "담는 signed_cookies 라 ID 토큰이 브라우저로 나간다 — 서버에 두는 세션 엔진을 쓰거나 "
        "post_logout_redirect_uri 를 뺀다"
    )
    return [Error(msg, id="kit_auth.E015")]
