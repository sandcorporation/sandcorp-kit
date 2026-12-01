"""세션·Bearer 경계(spec/modules/auth.md 「세션 경계」).

`SessionMiddleware`·`CsrfViewMiddleware` **앞**에 둔다.

- 세션 쿠키와 `Authorization: Bearer` 가 한 요청에 함께 오면 400 `ambiguous_credentials`.
- Bearer 만 온 요청은 CSRF 를 면제한다(쿠키를 읽지 않으므로 교차 사이트 위조가 성립하지 않는다).
"""

from __future__ import annotations

from collections.abc import Callable

from django.conf import settings
from django.http import HttpRequest, HttpResponse

from sandcorp_kit.auth.errors import AmbiguousCredentials
from sandcorp_kit.core.middleware import answer


def bearer_token(request: HttpRequest) -> str | None:
    scheme, _, value = request.headers.get("Authorization", "").partition(" ")
    return value.strip() or None if scheme.lower() == "bearer" else None


class CredentialBoundary:
    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        if "Authorization" in request.headers and bearer_token(request) is not None:
            if settings.SESSION_COOKIE_NAME in request.COOKIES:
                return answer(request, AmbiguousCredentials("세션과 Bearer 를 함께 보낼 수 없다"))
            request._dont_enforce_csrf_checks = True  # type: ignore[attr-defined]  # Django CSRF 면제 표시
        return self.get_response(request)
