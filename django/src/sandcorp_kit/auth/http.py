"""세션·소셜 로그인 HTTP(spec/openapi/auth.yaml, `ninja` extra).

`api.add_router("kit/auth/", router())` — 비밀번호 로그인·세션·재설정·TOTP.
`api.add_router("kit/auth/", social_router())` — 소셜 로그인과 외부 신원.

| `router()` | 동작 |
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

| `social_router(link=True)` | 동작 |
|---|---|
| `GET social/<제공자>/start/?intent=login 또는 link&next=` | 제공자 authorize 로 302 |
| `GET social/<제공자>/callback/` | 콜백 — `next` 가 있으면 302, 없으면 `{"status","provider"}` |
| `GET social/identities/` · `DELETE social/identities/<id>/` | 외부 신원·끊기(`link=True` 만) |

`link=False` 면 로그인만 받는다 — `start/`·`callback/` 두 길만 열고 `intent=link` 는 400 이다.
`MODES` 에 `session` 이 없으면 모든 길이 404 다. 모든 길(익명 포함)은 CSRF 보호다.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.views.decorators.csrf import ensure_csrf_cookie
from ninja import Query, Router, Schema
from ninja.decorators import decorate_view
from ninja.responses import Status
from pydantic import AfterValidator, ConfigDict, Field, WithJsonSchema, field_validator

from sandcorp_kit.audit.security import refuse
from sandcorp_kit.auth import session, social
from sandcorp_kit.auth.conf import SESSION, modes
from sandcorp_kit.auth.models import ExternalIdentity, TotpDevice
from sandcorp_kit.core.api import (
    JsonBody,
    KitIn,
    KitOut,
    errors,
    field_error,
    kit_router,
    object_body,
    seal,
)
from sandcorp_kit.core.errors import InvalidArgs, NotFound
from sandcorp_kit.core.redirect import safe_next


def _filled(value: object) -> object:
    if not isinstance(value, str) or not value:
        raise field_error("required")
    return value


def _text(value: object) -> object:
    if not isinstance(value, str):
        raise field_error("invalid")
    return value


_STRING = WithJsonSchema({"type": "string"})
_Filled = Annotated[Any, AfterValidator(_filled), _STRING]
_Text = Annotated[Any, AfterValidator(_text), _STRING]


def _body_config(*required: str) -> ConfigDict:
    # 칸마다 지금 code 로 거부하려고 검사를 validator 에 둔다 — 필수는 문서에 따로 적는다.
    return ConfigDict(extra="forbid", json_schema_extra={"required": list(required)})


def _filled_field() -> Any:
    return Field("", validate_default=True)


class KitAuthLoginIn(KitIn):
    model_config = _body_config("username", "password")

    username: _Filled = _filled_field()
    password: _Filled = _filled_field()


class KitAuthCodeIn(KitIn):
    model_config = _body_config("code")

    code: _Filled = _filled_field()


class KitAuthReauthIn(KitIn):
    model_config = _body_config("password")

    password: _Filled = _filled_field()
    code: _Text = None  # 없으면 None(보냈다면 글이어야 한다)


class KitAuthPasswordIn(KitIn):
    model_config = _body_config("password")

    password: _Filled = _filled_field()


class KitAuthResetIn(KitIn):
    model_config = _body_config("email")

    email: _Filled = _filled_field()


class KitAuthResetConfirmIn(KitIn):
    model_config = _body_config("token", "password")

    token: _Filled = _filled_field()
    password: _Filled = _filled_field()


class KitAuthSocialStartQuery(Schema):
    intent: Annotated[
        str, WithJsonSchema({"type": "string", "enum": ["login", "link"], "default": "login"})
    ] = "login"
    next: str = Field(
        "", description="같은 사이트 상대 경로(`/…`)만 — 절대 주소·`//`·`\\`·제어 문자는 무시"
    )

    @field_validator("intent")
    @classmethod
    def _known_intent(cls, value: str) -> str:
        if value not in ("login", "link"):
            raise field_error("invalid", "intent 는 login 또는 link")
        return value


class KitAuthLoginStatus(KitOut):
    status: Literal["ok", "totp_required"]


class KitAuthTotpDone(KitOut):
    status: Annotated[Literal["ok"], WithJsonSchema({"type": "string", "const": "ok"})]


class KitAuthSession(KitOut):
    user: str
    display: str
    recent_auth: bool
    totp: bool


class KitAuthResetSent(KitOut):
    status: Annotated[Literal["sent"], WithJsonSchema({"type": "string", "const": "sent"})]


class KitAuthTotpSetup(KitOut):
    secret: str
    uri: str


class KitAuthSocialDone(KitOut):
    status: Literal["ok", "totp_required", "linked"]
    provider: str


class KitAuthIdentity(KitOut):
    id: int
    provider: str
    email: str
    display_name: str
    linked_at: str = Field(json_schema_extra={"format": "date-time"})


class KitAuthIdentityList(KitOut):
    items: list[KitAuthIdentity]


# 콜백 질의는 어댑터가 통째로 읽는다 — 문서에만 싣는다.
_CALLBACK_QUERY = {
    "parameters": [
        {"in": "query", "name": name, "required": False, "schema": {"type": "string"}}
        for name in ("state", "code", "error")
    ]
}


def _session_on() -> None:
    """`MODES` 에 `session` 이 없으면 세션 HTTP 는 없는 것과 같다(404)."""
    if SESSION not in modes():
        raise NotFound("세션 로그인이 꺼져 있다")


def _signed_in(request: HttpRequest) -> object:
    return session.signed_in_user(request)


def router() -> Router:
    """비밀번호 로그인·세션·재설정·TOTP 길."""
    routes = kit_router("kit-auth")

    @routes.get(
        "csrf/",
        auth=None,
        throttle=[],
        response={204: None},
        operation_id="csrfCookie",
        url_name="kit-auth-csrf",
        summary="`csrftoken` 쿠키를 받는다",
    )
    @decorate_view(ensure_csrf_cookie)
    def csrf(request: HttpRequest) -> Status[None]:
        return Status(204, None)

    @routes.post(
        "login/",
        auth=None,
        throttle=[],
        response={200: KitAuthLoginStatus, **errors(400, 401, 429)},
        operation_id="login",
        url_name="kit-auth-login",
        summary="비밀번호 단계. TOTP 가 켜진 사용자는 `totp_required`",
    )
    def login(
        request: HttpRequest, payload: JsonBody[KitAuthLoginIn] = object_body()
    ) -> dict[str, str]:
        return {"status": session.login_password(request, payload.username, payload.password)}

    @routes.post(
        "login/totp/",
        auth=None,
        throttle=[],
        response={200: KitAuthTotpDone, **errors(400, 401, 429)},
        operation_id="loginTotp",
        url_name="kit-auth-login-totp",
        summary="TOTP 단계(비밀번호 단계 뒤 300초 안)",
    )
    def login_totp(
        request: HttpRequest, payload: JsonBody[KitAuthCodeIn] = object_body()
    ) -> dict[str, str]:
        session.login_totp(request, payload.code)
        return {"status": "ok"}

    @routes.post(
        "logout/",
        auth=None,
        throttle=[],
        response={204: None},
        operation_id="logout",
        url_name="kit-auth-logout",
        summary="세션 삭제. GET 은 405",
    )
    def logout(request: HttpRequest) -> Status[None]:
        session.logout(request)
        return Status(204, None)

    @routes.get(
        "session/",
        auth=_signed_in,
        throttle=[],
        response={200: KitAuthSession, **errors(401)},
        operation_id="currentSession",
        url_name="kit-auth-session",
    )
    def current(request: HttpRequest) -> dict[str, object]:
        user = session.signed_in_user(request)
        return {
            "user": str(user.pk),
            "display": user.get_username(),
            "recent_auth": session.has_recent_auth(request),
            "totp": TotpDevice.objects.filter(user_id=user.pk, confirmed=True).exists(),
        }

    @routes.post(
        "reauth/",
        auth=_signed_in,
        throttle=[],
        response={204: None, **errors(400, 401, 429)},
        operation_id="reauth",
        url_name="kit-auth-reauth",
        summary="최근 인증 갱신(비밀번호 + TOTP 가 켜졌으면 코드)",
    )
    def reauth(
        request: HttpRequest, payload: JsonBody[KitAuthReauthIn] = object_body()
    ) -> Status[None]:
        session.reauthenticate(request, payload.password, payload.code)
        return Status(204, None)

    @routes.post(
        "password/",
        auth=_signed_in,
        throttle=[],
        response={204: None, **errors(400, 401)},
        operation_id="changePassword",
        url_name="kit-auth-password",
        summary="비밀번호 변경(최근 인증). 다른 세션은 끊긴다",
    )
    def password(
        request: HttpRequest, payload: JsonBody[KitAuthPasswordIn] = object_body()
    ) -> Status[None]:
        session.change_password(request, payload.password)
        return Status(204, None)

    @routes.post(
        "password/reset/",
        auth=None,
        throttle=[],
        response={202: KitAuthResetSent, **errors(400)},
        operation_id="requestPasswordReset",
        url_name="kit-auth-password-reset",
        summary="재설정 메일. 계정 유무와 무관하게 같은 응답",
    )
    def password_reset(
        request: HttpRequest, payload: JsonBody[KitAuthResetIn] = object_body()
    ) -> Status[dict[str, str]]:
        session.request_password_reset(payload.email)
        return Status(202, {"status": "sent"})

    @routes.post(
        "password/reset/confirm/",
        auth=None,
        throttle=[],
        response={204: None, **errors(400)},
        operation_id="confirmPasswordReset",
        url_name="kit-auth-reset-confirm",
        summary="링크 토큰(30분·1회)으로 새 비밀번호",
    )
    def password_reset_confirm(
        request: HttpRequest, payload: JsonBody[KitAuthResetConfirmIn] = object_body()
    ) -> Status[None]:
        session.confirm_password_reset(payload.token, payload.password)
        return Status(204, None)

    @routes.post(
        "totp/",
        auth=_signed_in,
        throttle=[],
        response={201: KitAuthTotpSetup, **errors(401)},
        operation_id="setupTotp",
        url_name="kit-auth-totp",
        summary="새 공유 비밀(확인 전, 최근 인증)",
    )
    def totp_setup(request: HttpRequest) -> Status[dict[str, str]]:
        return Status(201, session.totp_setup(request))

    @routes.delete(
        "totp/",
        auth=_signed_in,
        throttle=[],
        response={204: None, **errors(401)},
        operation_id="disableTotp",
        url_name="kit-auth-totp",
        summary="TOTP 끄기(최근 인증)",
    )
    def totp_disable(request: HttpRequest) -> Status[None]:
        session.totp_disable(request)
        return Status(204, None)

    @routes.post(
        "totp/confirm/",
        auth=_signed_in,
        throttle=[],
        response={204: None, **errors(400, 401)},
        operation_id="confirmTotp",
        url_name="kit-auth-totp-confirm",
    )
    def totp_confirm(
        request: HttpRequest, payload: JsonBody[KitAuthCodeIn] = object_body()
    ) -> Status[None]:
        session.totp_confirm(request, payload.code)
        return Status(204, None)

    return seal(routes, gate=_session_on)


def _link_disabled() -> InvalidArgs:
    """`social_router(link=False)` 로 붙인 길은 `intent=link` 를 받지 않는다 — 신원은 만들지 않고
    잘못된 intent 와 같은 400 에 보안 기록 `auth.identity.link_refused`·`link_disabled`."""
    return refuse(
        InvalidArgs("이 길은 intent=link 를 받지 않는다", fields={"intent": ["invalid"]}),
        "auth.identity.link_refused",
        "link_disabled",
    )


def social_router(*, link: bool = True) -> Router:
    """소셜 시작·콜백과(`link=True`) 외부 신원 목록·끊기. 비밀번호 길은 붙이지 않는다."""
    routes = kit_router("kit-auth-social")

    @routes.get(
        "social/{provider}/start/",
        auth=None,
        throttle=[],
        response={302: None, **errors(400, 401, 404)},
        operation_id="startSocial",
        url_name="kit-auth-social-start",
        summary="제공자 authorize 로 보낸다. 연결(`link`)은 로그인·최근 인증",
    )
    def social_start(
        request: HttpRequest, provider: str, query: Query[KitAuthSocialStartQuery]
    ) -> HttpResponse:
        if query.intent == "link" and not link:
            raise _link_disabled()
        next_url = safe_next(query.next, "")
        return HttpResponseRedirect(social.start(request, provider, query.intent, next_url))  # type: ignore[arg-type]

    @routes.get(
        "social/{provider}/callback/",
        auth=None,
        throttle=[],
        response={200: KitAuthSocialDone, 302: None, **errors(400, 401, 404, 409)},
        operation_id="socialCallback",
        url_name="kit-auth-social-callback",
        summary="제공자 콜백. `next` 가 있었으면 302",
        openapi_extra=_CALLBACK_QUERY,
    )
    def social_callback(request: HttpRequest, provider: str) -> HttpResponse | dict[str, str]:
        result = social.finish(request, provider, request.GET.dict())
        if result.intent == "link":
            if not link:
                raise _link_disabled()
            social.link(request, result.profile)
            status = "linked"
        else:
            status = social.sign_in(request, result.profile)
        # 시작 때 이미 거른 값이지만 세션에서 꺼낸 값도 다시 거른다.
        target = safe_next(result.next_url, "")
        if target and status != "totp_required":
            return HttpResponseRedirect(target)
        return {"status": status, "provider": provider}

    if link:
        _identity_routes(routes)
    return seal(routes, gate=_session_on)


def _identity_routes(routes: Router) -> None:
    @routes.get(
        "social/identities/",
        auth=_signed_in,
        throttle=[],
        response={200: KitAuthIdentityList, **errors(401)},
        operation_id="listIdentities",
        url_name="kit-auth-social-identities",
    )
    def social_identities(request: HttpRequest) -> dict[str, object]:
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
        return {"items": items}

    @routes.delete(
        "social/identities/{int:identity_id}/",
        auth=_signed_in,
        throttle=[],
        response={204: None, **errors(401, 404, 409)},
        operation_id="unlinkIdentity",
        url_name="kit-auth-social-unlink",
        summary="끊기(최근 인증). 비밀번호 없는 사용자의 마지막 신원은 409",
    )
    def social_unlink(request: HttpRequest, identity_id: int) -> Status[None]:
        social.unlink(request, identity_id)
        return Status(204, None)
