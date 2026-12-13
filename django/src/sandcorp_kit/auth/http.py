"""세션·소셜 로그인·OAuth HTTP(spec/openapi/auth.yaml, `ninja` extra).

`api.add_router("kit/auth/", router())` — 비밀번호 로그인·세션·재설정·TOTP.
`api.add_router("kit/auth/", social_router())` — 소셜 로그인과 외부 신원.

| `router()` | 동작 |
|---|---|
| `GET csrf/` | CSRF 쿠키(`csrftoken`)를 받는다 — 204 |
| `POST login/` `{"username","password"}` | `{"status": "ok" 또는 "totp_required"}` |
| `POST login/totp/` `{"code"}` | TOTP 단계 |
| `POST logout/` | 세션 삭제(GET 은 405). 제공자 로그아웃 주소가 있으면 200, 없으면 204 |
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
`MODES` 에 `session` 이 없으면 위 두 Router 의 모든 길이 404 다. 위 길(익명 포함)은 모두 CSRF
보호다.

OAuth 길은 사이트 뿌리에 붙인다.

| Router | 동작 |
|---|---|
| `api.add_router("", oauth_router())` | `oauth/*` 와 인가 서버 메타데이터. |
| `api.add_router("", resource_router())` | `.well-known/oauth-protected-resource[/<경로>]` |

`oauth_router()` 는 `MODES` 에 `authorization_server` 가 없으면 모든 길이 404 이고 `auth` extra
(authlib)가 필요하다. `oauth/token`·`revoke`·`userinfo` 만 CSRF 면제다(클라이언트 인증·Bearer) —
`authorize` 와 동의 철회는 보호다. `resource_router()` 는 authlib 없이 돈다.
"""

from __future__ import annotations

from collections.abc import Callable
from functools import wraps
from typing import Annotated, Any, Literal

from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.views.decorators.csrf import ensure_csrf_cookie
from ninja import Query, Router, Schema
from ninja.decorators import decorate_view
from ninja.responses import Status
from pydantic import AfterValidator, ConfigDict, Field, WithJsonSchema, field_validator

from sandcorp_kit.audit.security import refuse
from sandcorp_kit.auth import issuer, keys, session, social
from sandcorp_kit.auth.conf import SESSION, modes
from sandcorp_kit.auth.models import ExternalIdentity, TotpDevice
from sandcorp_kit.auth.resource import protected_resource_metadata
from sandcorp_kit.core.api import (
    JsonBody,
    KitErrorBody,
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


class KitAuthEndSession(KitOut):
    end_session_url: str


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


def _no_store(view: Callable[..., HttpResponse]) -> Callable[..., HttpResponse]:
    """응답 헤더 `Cache-Control: no-store` — 돌려주는 주소에 ID 토큰이 든다."""

    @wraps(view)
    def wrapped(*args: Any, **kwargs: Any) -> HttpResponse:
        response = view(*args, **kwargs)
        response["Cache-Control"] = "no-store"
        return response

    return wrapped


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
        response={200: KitAuthEndSession, 204: None},
        operation_id="logout",
        url_name="kit-auth-logout",
        summary="세션 삭제. GET 은 405. 제공자 세션도 끝낼 주소가 있으면 200",
    )
    @decorate_view(_no_store)
    def logout(request: HttpRequest) -> Status[dict[str, str]] | Status[None]:
        url = session.logout(request)
        if url is None:
            return Status(204, None)
        return Status(200, {"end_session_url": url})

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
            status = social.sign_in(request, result.profile, result.id_token)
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


# ── OAuth 인가 서버·보호 자원 ──────────────────────────────────────────────

AUTHORIZE_PATH = "oauth/authorize"
TOKEN_PATH = "oauth/token"
REVOKE_PATH = "oauth/revoke"
USERINFO_PATH = "oauth/userinfo"
# authlib 이 폼을 직접 읽는다 — 문서에만 싣는다.
_FORM: dict[str, Any] = {"required": True, "content": {"application/x-www-form-urlencoded": {}}}
_JSON_CONTENT: dict[str, Any] = {"content": {"application/json": {}}}
_CONSENT_PAGE: dict[str, Any] = {"content": {"text/html": {"schema": {"type": "string"}}}}


class KitOauthError(KitOut):
    """RFC 6749 오류 — 응답은 authlib 이 만들고 이 Schema 는 문서에만 쓴다."""

    error: str
    error_description: str | None = None


class KitOauthUserinfo(KitOut):
    sub: str


class KitOauthJwks(KitOut):
    keys: list[dict[str, Any]]


class KitOauthMetadata(KitOut):
    issuer: str
    authorization_endpoint: str
    token_endpoint: str
    revocation_endpoint: str | None = None
    userinfo_endpoint: str | None = None
    jwks_uri: str
    scopes_supported: list[str] | None = None
    response_types_supported: list[str] | None = None
    grant_types_supported: list[str] | None = None
    code_challenge_methods_supported: list[str]
    token_endpoint_auth_methods_supported: list[str] | None = None
    revocation_endpoint_auth_methods_supported: list[str] | None = None
    subject_types_supported: list[str] | None = None
    id_token_signing_alg_values_supported: list[str] | None = None
    client_id_metadata_document_supported: bool | None = None


class KitOauthConsent(KitOut):
    id: int
    client_id: str
    client_name: str
    tenant: str
    scopes: list[str]
    granted_at: str


class KitOauthConsentList(KitOut):
    items: list[KitOauthConsent]


class KitProtectedResource(KitOut):
    resource: str
    authorization_servers: list[str]
    bearer_methods_supported: list[str]
    scopes_supported: list[str] | None = None


def _server_on() -> None:
    """`MODES` 에 `authorization_server` 가 없으면 인가 서버 끝점은 없는 것과 같다(404)."""
    if not issuer.enabled():
        raise NotFound("인가 서버가 꺼져 있다")


def oauth_router() -> Router:
    """인가 서버 길 — `api.add_router("", oauth_router())`(사이트 뿌리)."""
    from sandcorp_kit.auth import server  # authlib — 자원 서버만 쓰는 설치에는 없다

    routes = kit_router("kit-auth-server")

    def authorize(request: HttpRequest) -> HttpResponse:
        return server.authorize(request)

    def consent(request: HttpRequest) -> HttpResponse:
        return server.authorize(request)

    for method, view, operation_id, summary, responses, extra in (
        (
            "GET",
            authorize,
            "oauthAuthorize",
            "인가 요청(로그인한 세션)",
            {200: None, 302: None, 400: KitOauthError | KitErrorBody},
            {"responses": {200: _CONSENT_PAGE}},
        ),
        (
            "POST",
            consent,
            "oauthConsent",
            "동의 화면의 결정",
            {200: None, 302: None, 400: KitOauthError | KitErrorBody},
            {"requestBody": _FORM, "responses": {200: _CONSENT_PAGE}},
        ),
    ):
        routes.api_operation(
            [method],
            AUTHORIZE_PATH,
            auth=None,  # 비로그인은 로그인 화면으로 302(본체)
            throttle=[],
            response=responses,
            operation_id=operation_id,
            url_name="kit-oauth-authorize",
            summary=summary,
            openapi_extra=extra,
        )(view)

    @routes.post(
        TOKEN_PATH,
        auth=None,
        throttle=[],
        response={200: None, 400: None, 401: None},
        operation_id="oauthToken",
        url_name="kit-oauth-token",
        summary="코드·리프레시 교환",
        openapi_extra={
            "requestBody": _FORM,
            "responses": {200: _JSON_CONTENT, 400: _JSON_CONTENT, 401: _JSON_CONTENT},
        },
    )
    def token(request: HttpRequest) -> HttpResponse:
        return server.token(request)

    @routes.post(
        REVOKE_PATH,
        auth=None,
        throttle=[],
        response={200: None, 400: None, 401: None},
        operation_id="oauthRevoke",
        url_name="kit-oauth-revoke",
        summary="RFC 7009 폐기",
        openapi_extra={
            "requestBody": _FORM,
            "responses": {200: _JSON_CONTENT, 400: _JSON_CONTENT, 401: _JSON_CONTENT},
        },
    )
    def revoke(request: HttpRequest) -> HttpResponse:
        return server.revoke(request)

    def userinfo_get(request: HttpRequest) -> dict[str, str]:
        return {"sub": server.userinfo_subject(request)}

    def userinfo_post(request: HttpRequest) -> dict[str, str]:
        return {"sub": server.userinfo_subject(request)}

    for method, userinfo, operation_id in (
        ("GET", userinfo_get, "oauthUserinfo"),
        ("POST", userinfo_post, "oauthUserinfoPost"),
    ):
        routes.api_operation(
            [method],
            USERINFO_PATH,
            auth=None,  # Bearer 는 본체가 검증한다(`BearerMiddleware` 는 `/oauth/` 를 건너뛴다)
            throttle=[],
            response={200: KitOauthUserinfo, **errors(401)},
            operation_id=operation_id,
            url_name="kit-oauth-userinfo",
            summary="`openid` 토큰의 주체",
        )(userinfo)

    @routes.get(
        "oauth/jwks.json",
        auth=None,
        throttle=[],
        response={200: KitOauthJwks},
        operation_id="oauthJwks",
        url_name="kit-oauth-jwks",
        summary="서명 공개키",
    )
    def jwks(request: HttpRequest) -> dict[str, list[dict[str, str]]]:
        return keys.jwks()

    @routes.get(
        "oauth/consents",
        auth=_signed_in,
        throttle=[],
        response={200: KitOauthConsentList, **errors(401)},
        operation_id="oauthConsents",
        url_name="kit-oauth-consents",
        summary="내 유효한 동의",
    )
    def consents(request: HttpRequest) -> dict[str, object]:
        return {"items": server.list_consents(session.signed_in_user(request).pk)}

    @routes.post(
        "oauth/consents/{int:consent_id}/revoke",
        auth=_signed_in,
        throttle=[],
        response={204: None, **errors(401, 404)},
        operation_id="oauthConsentRevoke",
        url_name="kit-oauth-revoke-consent",
        summary="동의 철회",
    )
    def consent_revoke(request: HttpRequest, consent_id: int) -> Status[None]:
        server.revoke_own_consent(session.signed_in_user(request).pk, consent_id)
        return Status(204, None)

    # 같은 본문 두 주소 — OIDC 와 RFC 8414.
    for path, operation_id, url_name in (
        (".well-known/openid-configuration", "oauthOpenidConfiguration", "kit-oidc-configuration"),
        (".well-known/oauth-authorization-server", "oauthServerMetadata", "kit-oauth-metadata"),
    ):

        def server_metadata(request: HttpRequest) -> dict[str, object]:
            return server.metadata()

        routes.get(
            path,
            auth=None,
            throttle=[],
            response={200: KitOauthMetadata, **errors(404)},
            operation_id=operation_id,
            url_name=url_name,
            summary="인가 서버 메타데이터",
        )(server_metadata)

    return seal(routes, exempt=(TOKEN_PATH, REVOKE_PATH, USERINFO_PATH), gate=_server_on)


def resource_router() -> Router:
    """보호 자원 메타데이터 — `api.add_router("", resource_router())`(사이트 뿌리)."""
    routes = kit_router("kit-auth-resource")
    base = ".well-known/oauth-protected-resource"

    # 끝 슬래시 주소는 같은 문서라 OpenAPI 에 싣지 않는다.
    for path, operation_id, url_name, documented in (
        (base, "protectedResource", "kit-protected-resource", True),
        (base + "/", "protectedResourceSlash", "kit-protected-resource-slash", False),
    ):

        def root(request: HttpRequest) -> dict[str, object]:
            return protected_resource_metadata()

        routes.get(
            path,
            auth=None,
            throttle=[],
            response={200: KitProtectedResource, **errors(404)},
            operation_id=operation_id,
            url_name=url_name,
            summary="보호 자원 메타데이터(경로 없는 자원)",
            include_in_schema=documented,
        )(root)

    @routes.get(
        base + "/{path:rest}",
        auth=None,
        throttle=[],
        response={200: KitProtectedResource, **errors(404)},
        operation_id="protectedResourcePath",
        url_name="kit-protected-resource-path",
        summary="보호 자원 메타데이터(RFC 9728)",
    )
    def of_path(request: HttpRequest, rest: str) -> dict[str, object]:
        return protected_resource_metadata(rest)

    return seal(routes)
