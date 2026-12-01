"""세션 쿠키 설정 검사 — `Secure`·`HttpOnly`·`SameSite=Lax`, CSRF 미들웨어."""

from __future__ import annotations

from collections.abc import Sequence

from django.apps import AppConfig
from django.conf import settings
from django.core.checks import CheckMessage, Tags, Warning, register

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
