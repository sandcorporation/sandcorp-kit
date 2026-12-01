"""세션 로그인 HTTP(spec/openapi/auth.yaml) — `path("kit/auth/", include(auth_urls()))`.

| 길 | 동작 |
|---|---|
| `GET csrf/` | CSRF 쿠키(`csrftoken`)를 받는다 — 204 |
| `POST login/` `{"username","password"}` | `{"status": "ok" 또는 "totp_required"}` |
| `POST login/totp/` `{"code"}` | TOTP 단계 |
| `POST logout/` | 세션 삭제(GET 은 405) |
| `GET session/` | 지금 세션 |
| `POST reauth/` `{"password","code"?}` | 최근 인증 갱신 |
| `POST password/` `{"password"}` | 변경(최근 인증) |
| `POST password/reset/` `{"email"}` | 재설정 메일 — 언제나 202 |
| `POST password/reset/confirm/` `{"token","password"}` | 재설정 |
| `POST totp/` · `POST totp/confirm/` `{"code"}` · `DELETE totp/` | TOTP 켜기·확인·끄기 |
"""

from __future__ import annotations

import json
from collections.abc import Mapping

from django.http import HttpRequest, HttpResponse, JsonResponse
from django.urls import URLPattern, path
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from sandcorp_kit.auth import session
from sandcorp_kit.auth.models import TotpDevice
from sandcorp_kit.core.errors import InvalidArgs


def _body(
    request: HttpRequest, required: set[str], optional: frozenset[str] = frozenset()
) -> dict[str, str]:
    try:
        body = json.loads(request.body or b"{}")
    except ValueError as error:
        raise InvalidArgs("JSON 본문이 필요하다") from error
    if not isinstance(body, dict):
        raise InvalidArgs("JSON 객체가 필요하다")
    fields: dict[str, list[str]] = {k: ["not_allowed"] for k in body.keys() - required - optional}
    for key in required:
        if not isinstance(body.get(key), str) or not body[key]:
            fields[key] = ["required"]
    for key in optional & body.keys():
        if not isinstance(body[key], str):
            fields[key] = ["invalid"]
    if fields:
        raise InvalidArgs("요청 본문이 틀렸다", fields=fields)
    return {k: v for k, v in body.items()}


def _json(data: Mapping[str, object], status: int = 200) -> JsonResponse:
    return JsonResponse(data, status=status, json_dumps_params={"ensure_ascii": False})


def _signed_in(request: HttpRequest) -> None:
    session.signed_in_user(request)


@require_GET
@ensure_csrf_cookie
def csrf(request: HttpRequest) -> HttpResponse:
    return HttpResponse(status=204)


@require_POST
def login(request: HttpRequest) -> JsonResponse:
    body = _body(request, {"username", "password"})
    return _json({"status": session.login_password(request, body["username"], body["password"])})


@require_POST
def login_totp(request: HttpRequest) -> JsonResponse:
    session.login_totp(request, _body(request, {"code"})["code"])
    return _json({"status": "ok"})


@require_POST
def logout(request: HttpRequest) -> HttpResponse:
    session.logout(request)
    return HttpResponse(status=204)


@require_GET
def current(request: HttpRequest) -> JsonResponse:
    user = session.signed_in_user(request)
    return _json(
        {
            "user": str(user.pk),
            "display": user.get_username(),
            "recent_auth": session.has_recent_auth(request),
            "totp": TotpDevice.objects.filter(user_id=user.pk, confirmed=True).exists(),
        }
    )


@require_POST
def reauth(request: HttpRequest) -> HttpResponse:
    _signed_in(request)
    body = _body(request, {"password"}, frozenset({"code"}))
    session.reauthenticate(request, body["password"], body.get("code"))
    return HttpResponse(status=204)


@require_POST
def password(request: HttpRequest) -> HttpResponse:
    _signed_in(request)
    session.change_password(request, _body(request, {"password"})["password"])
    return HttpResponse(status=204)


@require_POST
def password_reset(request: HttpRequest) -> JsonResponse:
    session.request_password_reset(_body(request, {"email"})["email"])
    return _json({"status": "sent"}, status=202)


@require_POST
def password_reset_confirm(request: HttpRequest) -> HttpResponse:
    body = _body(request, {"token", "password"})
    session.confirm_password_reset(body["token"], body["password"])
    return HttpResponse(status=204)


@require_http_methods(["POST", "DELETE"])
def totp(request: HttpRequest) -> HttpResponse:
    _signed_in(request)
    if request.method == "DELETE":
        session.totp_disable(request)
        return HttpResponse(status=204)
    return _json(session.totp_setup(request), status=201)


@require_POST
def totp_confirm(request: HttpRequest) -> HttpResponse:
    _signed_in(request)
    session.totp_confirm(request, _body(request, {"code"})["code"])
    return HttpResponse(status=204)


def auth_urls() -> list[URLPattern]:
    return [
        path("csrf/", csrf, name="kit-auth-csrf"),
        path("login/", login, name="kit-auth-login"),
        path("login/totp/", login_totp, name="kit-auth-login-totp"),
        path("logout/", logout, name="kit-auth-logout"),
        path("session/", current, name="kit-auth-session"),
        path("reauth/", reauth, name="kit-auth-reauth"),
        path("password/", password, name="kit-auth-password"),
        path("password/reset/", password_reset, name="kit-auth-password-reset"),
        path("password/reset/confirm/", password_reset_confirm, name="kit-auth-reset-confirm"),
        path("totp/", totp, name="kit-auth-totp"),
        path("totp/confirm/", totp_confirm, name="kit-auth-totp-confirm"),
    ]
