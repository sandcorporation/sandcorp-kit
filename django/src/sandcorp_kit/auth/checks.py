"""시스템 검사 — 세션 쿠키(`Secure`·`HttpOnly`·`SameSite=Lax`)·CSRF 미들웨어, `MODES`."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from django.apps import AppConfig
from django.conf import settings
from django.core.checks import CheckMessage, Error, Tags, Warning, register
from django.core.exceptions import ImproperlyConfigured

from sandcorp_kit.auth.conf import RESOURCE_SERVER, auth_section, modes
from sandcorp_kit.auth.tokens import parse_scope_map

_CSRF = "django.middleware.csrf.CsrfViewMiddleware"
_BOUNDARY = "sandcorp_kit.auth.middleware.CredentialBoundary"


@register(Tags.security)
def check_session_cookies(
    app_configs: Sequence[AppConfig] | None = None, **_: object
) -> list[CheckMessage]:
    found: list[CheckMessage] = []
    if not settings.SESSION_COOKIE_SECURE:
        found.append(Warning("SESSION_COOKIE_SECURE 가 꺼져 있다", id="kit_auth.W001"))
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
    if auth_section().get("TRUSTED_ISSUERS") and RESOURCE_SERVER not in on:
        msg = "TRUSTED_ISSUERS 가 있지만 MODES 에 resource_server 가 없어 쓰이지 않는다"
        return [Warning(msg, id="kit_auth.W006")]
    return []


@register()
def check_scope_maps(
    app_configs: Sequence[AppConfig] | None = None, **_: object
) -> list[CheckMessage]:
    """`TRUSTED_ISSUERS[i]["scope_map"]` 의 값은 스코프 패턴이어야 한다(키는 발급자 마음)."""
    issuers = auth_section().get("TRUSTED_ISSUERS") or []
    if not isinstance(issuers, Sequence) or isinstance(issuers, str):
        return []
    found: list[CheckMessage] = []
    for index, entry in enumerate(issuers):
        if not isinstance(entry, Mapping):
            continue
        try:
            parse_scope_map(entry.get("scope_map"))
        except ImproperlyConfigured as exc:
            found.append(Error(f"TRUSTED_ISSUERS[{index}]: {exc}", id="kit_auth.E002"))
    return found
