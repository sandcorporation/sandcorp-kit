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
| `GET social/<제공자>/start/?intent=login 또는 link&next=` | 제공자 authorize 로 302 |
| `GET social/<제공자>/callback/` | 콜백 — `next` 가 있으면 302, 없으면 `{"status","provider"}` |
| `GET social/identities/` · `DELETE social/identities/<id>/` | 연결된 외부 신원·끊기(최근 인증) |
"""

from __future__ import annotations

import functools
import json
from collections.abc import Callable, Mapping
from typing import Concatenate

from django.http import HttpRequest, HttpResponse, HttpResponseRedirect, JsonResponse
from django.urls import URLPattern, path
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from sandcorp_kit.audit.security import refuse
from sandcorp_kit.auth import session, social
from sandcorp_kit.auth.conf import SESSION, modes
from sandcorp_kit.auth.models import ExternalIdentity, TotpDevice
from sandcorp_kit.core.errors import InvalidArgs, NotFound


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


def _link_disabled() -> InvalidArgs:
    """`social_urls(link=False)` 로 붙인 길은 `intent=link` 를 받지 않는다 — 신원은 만들지 않고
    잘못된 intent 와 같은 400 에 보안 기록 `auth.identity.link_refused`·`link_disabled`."""
    return refuse(
        InvalidArgs("이 길은 intent=link 를 받지 않는다", fields={"intent": ["invalid"]}),
        "auth.identity.link_refused",
        "link_disabled",
    )


@require_GET
def social_start(request: HttpRequest, provider: str, allow_link: bool = True) -> HttpResponse:
    intent = request.GET.get("intent", "login")
    if intent not in ("login", "link"):
        raise InvalidArgs("intent 는 login 또는 link", fields={"intent": ["invalid"]})
    if intent == "link" and not allow_link:
        raise _link_disabled()
    next_url = request.GET.get("next", "")
    if not url_has_allowed_host_and_scheme(
        next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        next_url = ""
    return HttpResponseRedirect(social.start(request, provider, intent, next_url))  # type: ignore[arg-type]


@require_GET
def social_callback(request: HttpRequest, provider: str, allow_link: bool = True) -> HttpResponse:
    result = social.finish(request, provider, request.GET.dict())
    if result.intent == "link":
        if not allow_link:
            raise _link_disabled()
        social.link(request, result.profile)
        status = "linked"
    else:
        status = social.sign_in(request, result.profile)
    if result.next_url and status != "totp_required":
        return HttpResponseRedirect(result.next_url)
    return _json({"status": status, "provider": provider})


@require_GET
def social_identities(request: HttpRequest) -> JsonResponse:
    user = session.signed_in_user(request)
    rows = ExternalIdentity.objects.filter(user_id=user.pk).order_by("pk")
    items = [
        {
            "id": row.pk,
            "provider": row.provider,
            "email": row.email,
            "display_name": row.display_name,
            "linked_at": row.linked_at.isoformat(),
        }
        for row in rows
    ]
    return _json({"items": items})


@require_http_methods(["DELETE"])
def social_unlink(request: HttpRequest, identity_id: int) -> HttpResponse:
    social.unlink(request, identity_id)
    return HttpResponse(status=204)


def _session_mode[**P](
    view: Callable[Concatenate[HttpRequest, P], HttpResponse],
) -> Callable[Concatenate[HttpRequest, P], HttpResponse]:
    """`MODES` 에 `session` 이 없으면 세션 HTTP 는 없는 것과 같다(404)."""

    @functools.wraps(view)
    def gated(request: HttpRequest, /, *args: P.args, **kwargs: P.kwargs) -> HttpResponse:
        if SESSION not in modes():
            raise NotFound("세션 로그인이 꺼져 있다")
        return view(request, *args, **kwargs)

    return gated


def _route(
    route: str, view: Callable[..., HttpResponse], name: str, **kwargs: object
) -> URLPattern:
    return path(route, _session_mode(view), kwargs or None, name=name)


def social_urls(*, link: bool = True) -> list[URLPattern]:
    """소셜 시작·콜백 두 길만 — 비밀번호 로그인·재설정·TOTP·연결 해제는 붙이지 않는다.
    `path("kit/auth/", include(social_urls()))`. route 이름은 `auth_urls()` 와 같다.
    `link=False` 면 `intent=link` 시작을 400 으로 거부한다(로그인만 받는다)."""
    return [
        _route(
            "social/<str:provider>/start/",
            social_start,
            "kit-auth-social-start",
            allow_link=link,
        ),
        _route(
            "social/<str:provider>/callback/",
            social_callback,
            "kit-auth-social-callback",
            allow_link=link,
        ),
    ]


def auth_urls() -> list[URLPattern]:
    return [
        _route("csrf/", csrf, "kit-auth-csrf"),
        _route("login/", login, "kit-auth-login"),
        _route("login/totp/", login_totp, "kit-auth-login-totp"),
        _route("logout/", logout, "kit-auth-logout"),
        _route("session/", current, "kit-auth-session"),
        _route("reauth/", reauth, "kit-auth-reauth"),
        _route("password/", password, "kit-auth-password"),
        _route("password/reset/", password_reset, "kit-auth-password-reset"),
        _route("password/reset/confirm/", password_reset_confirm, "kit-auth-reset-confirm"),
        _route("totp/", totp, "kit-auth-totp"),
        _route("totp/confirm/", totp_confirm, "kit-auth-totp-confirm"),
        _route("social/identities/", social_identities, "kit-auth-social-identities"),
        _route("social/identities/<int:identity_id>/", social_unlink, "kit-auth-social-unlink"),
        *social_urls(),
    ]
