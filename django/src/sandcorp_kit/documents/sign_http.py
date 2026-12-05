"""전자서명 HTTP(`ninja` extra) — `documents.http.router` 가 같은 접두 아래에 붙인다.

발행자(주체 필요):

| 길 | 뜻 |
|---|---|
| `POST documents/<id>/sign-requests` | 요청 `{signer_name, signer_contact, ttl_days?}` → 201 |
| `GET documents/<id>/sign-requests` | 그 문서의 요청 목록 (`documents.read`) |
| `GET sign-requests/<id>` | 요청 하나(토큰·연락처 원문 없음) |
| `GET sign-requests/<id>/completed` | 완료본 내려받기 서명 주소 `{url}` |

서명자(로그인·CSRF 없음 — 토큰이 곧 입장권, 성공 응답은 `no-store`):

| 길 | 뜻 |
|---|---|
| `GET sign/<token>` | 요청 정보·동의 문구 |
| `POST sign/<token>/code` | 연락처로 코드 발송 |
| `POST sign/<token>/verify` | `{code}` → 열람 증표 `{access, expires_at}` |
| `GET sign/<token>/document` | 서명할 PDF (`X-Sign-Access` 머리) |
| `POST sign/<token>/sign` | 서명 `{method, consent, consent_version, image?, typed_name?}` |
| `POST sign/<token>/decline` | 거절 |
| `GET sign/<token>/page` | 서명 화면(HTML) |
| `GET completed/<token>` | 교부 링크로 완료본 PDF |
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Any

from django.http import HttpRequest, HttpResponse
from ninja import Header, Router, Schema
from ninja.responses import Status
from pydantic import ConfigDict, Field, WithJsonSchema, field_validator

from sandcorp_kit.core.api import (
    TENANT_HEADER,
    JsonBody,
    KitCoreError,
    KitIn,
    KitOut,
    PrincipalOf,
    errors,
    field_error,
    headers,
    object_body,
)
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.documents import signing
from sandcorp_kit.documents.schemas import (
    ContactKind,
    DateTime,
    Filled,
    NullableDateTime,
    SignStatus,
    Text,
    string,
)
from sandcorp_kit.documents.serialize import request_json
from sandcorp_kit.perm.check import require

ACCESS_HEADER = "X-Sign-Access"
_PAGE = Path(__file__).resolve().parent / "builtin" / "sign_page.html"
_PAGE_CSP = (
    "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
    "img-src 'self' data: blob:; connect-src 'self'; frame-src blob:; object-src 'none'; "
    "base-uri 'none'; form-action 'none'"
)

# 서명자 길 — CSRF 를 걸지 않는다(로그인·쿠키가 없다). `seal(exempt=…)` 가 받는 등록 경로.
SIGNER_PATHS = (
    "sign/{token}",
    "sign/{token}/code",
    "sign/{token}/verify",
    "sign/{token}/document",
    "sign/{token}/sign",
    "sign/{token}/decline",
    "sign/{token}/page",
    "completed/{token}",
)

_Flag = Annotated[Any, WithJsonSchema({"type": "boolean"})]
_Days = Annotated[Any, WithJsonSchema({"type": "integer", "minimum": 1, "maximum": 30})]
_Name = Annotated[Any, Filled, string(maxLength=100)]
_Required = Annotated[Any, Filled, string()]
_Code = Annotated[Any, Filled, string(pattern="^[0-9]{6}$")]
_Method = Annotated[Any, Filled, string(enum=["draw", "typed"])]
_Optional = Annotated[Any, Text, string()]


class KitSignRequestIn(KitIn):
    model_config = ConfigDict(json_schema_extra={"required": ["signer_name", "signer_contact"]})

    ttl_days: _Days = None
    signer_name: _Name = Field("", validate_default=True)
    signer_contact: _Required = Field("", validate_default=True)

    @field_validator("ttl_days")
    @classmethod
    def _integer(cls, value: object) -> object:
        if value is not None and (not isinstance(value, int) or isinstance(value, bool)):
            raise field_error("invalid", "유효 기간은 정수")
        return value


class KitSignVerifyIn(KitIn):
    model_config = ConfigDict(json_schema_extra={"required": ["code"]})

    code: _Code = Field("", validate_default=True)


class KitSignIn(KitIn):
    model_config = ConfigDict(
        json_schema_extra={"required": ["method", "consent", "consent_version"]}
    )

    method: _Method = Field("", validate_default=True)
    consent: _Flag = None  # 참이 아니면 서비스가 거부한다
    consent_version: _Required = Field("", validate_default=True)
    image: _Optional = ""
    typed_name: _Optional = ""


class KitSignAccessHeader(Schema):
    # 머리가 없으면 400 이 아니라 서비스의 403 이다 — 문서에만 필수로 싣는다.
    model_config = ConfigDict(json_schema_extra={"required": [ACCESS_HEADER]})

    access: str = Field("", alias="X-Sign-Access", description="코드 확인이 준 열람 증표")


class KitSignRequest(KitOut):
    id: str
    document: str
    document_sha256: str
    document_revision: int
    signer_name: str
    contact_kind: ContactKind
    contact_hint: str
    status: SignStatus
    expires_at: DateTime
    created_at: DateTime
    viewed_at: NullableDateTime
    decided_at: NullableDateTime
    completed: bool
    completed_sha256: str
    delivered_at: NullableDateTime


class KitSignRequestList(KitOut):
    sign_requests: list[KitSignRequest]


class KitSignCompletedUrl(KitOut):
    url: str


class KitSignLink(KitOut):
    request: str
    status: str
    number: str
    type: str
    pages: int
    contact_kind: ContactKind
    contact_hint: str
    expires_at: DateTime
    consent_text: str
    consent_version: str
    code_verified: bool


class KitSignCodeSent(KitOut):
    expires_at: DateTime
    remaining: int


class KitSignAccess(KitOut):
    access: str
    expires_at: DateTime


class KitSignDone(KitOut):
    request: str
    signed_at: DateTime
    completed: bool


class KitSignDeclined(KitOut):
    status: Annotated[str, WithJsonSchema({"type": "string", "enum": ["declined"]})]


def _private[R: HttpResponse](response: R) -> R:
    response["Cache-Control"] = "no-store"
    response["Referrer-Policy"] = "no-referrer"
    response["X-Robots-Tag"] = "noindex"
    return response


def _client(request: HttpRequest) -> tuple[str, str]:
    """서명 증적에 남길 (접속 주소, UA) — 주소는 감사 `IP_STORAGE` 형식 그대로."""
    from sandcorp_kit.audit.ip import client_ip, store

    return store(client_ip(request)), request.headers.get("User-Agent", "")[:255]


def _pdf(data: bytes, name: str) -> HttpResponse:
    response = HttpResponse(data, content_type="application/pdf")
    response["Content-Disposition"] = f'inline; filename="{name}"'
    response["X-Content-Type-Options"] = "nosniff"
    return _private(response)


def _file(media: str, **schema: str) -> dict[str, Any]:
    """JSON 이 아닌 200 응답의 문서 조각."""
    return {"responses": {200: {"content": {media: {"schema": {"type": "string", **schema}}}}}}


def add_operations(routes: Router, principal_of: PrincipalOf) -> None:
    tenant = headers(TENANT_HEADER)

    def who(request: HttpRequest) -> Principal:
        return request.auth  # type: ignore[attr-defined, no-any-return]  # `auth` 결과

    def requester(request: HttpRequest) -> Principal:
        """본문보다 먼저 — 로그인 안 한 요청은 401, 스코프 없는 요청은 403."""
        principal = principal_of(request)
        require(principal, signing.SCOPE_SIGN)
        return principal

    # --- 발행자 ---

    @routes.post(
        "documents/{document_id}/sign-requests",
        auth=requester,
        throttle=[],
        response={201: KitSignRequest, 501: KitCoreError, **errors(400, 401, 403, 404, 409)},
        operation_id="createSignRequest",
        url_name="kit-sign-requests",
        summary="서명 요청 — 링크를 서명자에게 보낸다",
        openapi_extra=tenant,
    )
    def create(
        request: HttpRequest, document_id: str, payload: JsonBody[KitSignRequestIn] = object_body()
    ) -> Status[dict[str, object]]:
        req = signing.request_signature(
            who(request),
            document_id,
            signer_name=payload.signer_name,
            signer_contact=payload.signer_contact,
            ttl_days=payload.ttl_days,
        )
        return Status(201, request_json(req))

    @routes.get(
        "documents/{document_id}/sign-requests",
        auth=principal_of,
        throttle=[],
        response={200: KitSignRequestList, **errors(401, 403, 404)},
        operation_id="listSignRequests",
        url_name="kit-sign-requests",
        summary="그 문서의 서명 요청 목록",
        openapi_extra=tenant,
    )
    def listing(request: HttpRequest, document_id: str) -> dict[str, object]:
        found = signing.list_requests(who(request), document_id)
        return {"sign_requests": [request_json(r) for r in found]}

    @routes.get(
        "sign-requests/{request_id}",
        auth=principal_of,
        throttle=[],
        response={200: KitSignRequest, **errors(401, 403, 404)},
        operation_id="getSignRequest",
        url_name="kit-sign-request",
        summary="서명 요청 하나",
        openapi_extra=tenant,
    )
    def detail(request: HttpRequest, request_id: str) -> dict[str, object]:
        return request_json(signing.get_request(who(request), request_id))

    @routes.get(
        "sign-requests/{request_id}/completed",
        auth=principal_of,
        throttle=[],
        response={200: KitSignCompletedUrl, **errors(401, 403, 404, 409)},
        operation_id="getSignedDocumentUrl",
        url_name="kit-sign-completed",
        summary="완료본 내려받기 서명 주소",
        openapi_extra=tenant,
    )
    def completed(request: HttpRequest, request_id: str) -> dict[str, object]:
        return {"url": signing.completed_url(who(request), request_id)}

    # --- 서명자 ---

    @routes.get(
        "sign/{token}",
        auth=None,
        throttle=[],
        response={200: KitSignLink, **errors(404, 409)},
        operation_id="getSignLink",
        url_name="kit-sign-info",
        summary="서명자 — 링크 정보와 동의 문구",
    )
    def info(request: HttpRequest, response: HttpResponse, token: str) -> dict[str, object]:
        got = signing.link_info(token)
        _private(response)
        return {
            "request": got.request,
            "status": got.status,
            "number": got.number,
            "type": got.type,
            "pages": got.pages,
            "contact_kind": got.contact_kind,
            "contact_hint": got.contact_hint,
            "expires_at": got.expires_at.isoformat(),
            "consent_text": got.consent_text,
            "consent_version": got.consent_version,
            "code_verified": got.code_verified,
        }

    @routes.post(
        "sign/{token}/code",
        auth=None,
        throttle=[],
        response={200: KitSignCodeSent, **errors(404, 409)},
        operation_id="sendSignCode",
        url_name="kit-sign-code",
        summary="서명자 — 연락처로 확인 코드를 보낸다",
    )
    def code(request: HttpRequest, response: HttpResponse, token: str) -> dict[str, object]:
        sent = signing.send_code(token)
        _private(response)
        return {"expires_at": sent.expires_at.isoformat(), "remaining": sent.remaining}

    @routes.post(
        "sign/{token}/verify",
        auth=None,
        throttle=[],
        response={200: KitSignAccess, **errors(400, 404, 409)},
        operation_id="verifySignCode",
        url_name="kit-sign-verify",
        summary="서명자 — 코드를 확인하고 열람 증표를 받는다",
    )
    def verify(
        request: HttpRequest,
        response: HttpResponse,
        token: str,
        payload: JsonBody[KitSignVerifyIn] = object_body(),
    ) -> dict[str, object]:
        granted = signing.verify_code(token, payload.code)
        _private(response)
        return {"access": granted.token, "expires_at": granted.expires_at.isoformat()}

    @routes.get(
        "sign/{token}/document",
        auth=None,
        throttle=[],
        response={200: None, **errors(403, 404, 409)},
        operation_id="getSignDocument",
        url_name="kit-sign-document",
        summary="서명자 — 서명할 PDF",
        openapi_extra=_file("application/pdf", format="binary"),
    )
    def document(
        request: HttpRequest, token: str, credentials: Header[KitSignAccessHeader]
    ) -> HttpResponse:
        return _pdf(signing.serve_document(token, credentials.access), "document.pdf")

    @routes.post(
        "sign/{token}/sign",
        auth=None,
        throttle=[],
        response={200: KitSignDone, **errors(400, 403, 404, 409)},
        operation_id="signDocument",
        url_name="kit-sign-sign",
        summary="서명자 — 동의하고 서명한다",
    )
    def sign(
        request: HttpRequest,
        response: HttpResponse,
        token: str,
        credentials: Header[KitSignAccessHeader],
        payload: JsonBody[KitSignIn] = object_body(),
    ) -> dict[str, object]:
        address, agent = _client(request)
        done = signing.sign(
            token,
            credentials.access,
            method=payload.method,
            consent_accepted=payload.consent,
            consent_version=payload.consent_version,
            image=payload.image,
            typed_name=payload.typed_name,
            ip=address,
            user_agent=agent,
        )
        _private(response)
        return {
            "request": done.request,
            "signed_at": done.signed_at.isoformat(),
            "completed": done.completed,
        }

    @routes.post(
        "sign/{token}/decline",
        auth=None,
        throttle=[],
        response={200: KitSignDeclined, **errors(403, 404, 409)},
        operation_id="declineSign",
        url_name="kit-sign-decline",
        summary="서명자 — 거절한다",
    )
    def decline(
        request: HttpRequest,
        response: HttpResponse,
        token: str,
        credentials: Header[KitSignAccessHeader],
    ) -> dict[str, object]:
        signing.decline(token, credentials.access)
        _private(response)
        return {"status": "declined"}

    @routes.get(
        "sign/{token}/page",
        auth=None,
        throttle=[],
        response={200: None, **errors(404, 409)},
        operation_id="getSignPage",
        url_name="kit-sign-page",
        summary="서명자 — 서명 화면",
        openapi_extra=_file("text/html"),
    )
    def page(request: HttpRequest, token: str) -> HttpResponse:
        signing.link_info(token)  # 모양·해시·만료를 먼저 — 틀린 링크는 화면도 없다
        response = HttpResponse(_PAGE.read_text(encoding="utf-8"), content_type="text/html")
        response["Content-Security-Policy"] = _PAGE_CSP
        return _private(response)

    @routes.get(
        "completed/{token}",
        auth=None,
        throttle=[],
        response={200: None, **errors(404, 409)},
        operation_id="downloadSignedDocument",
        url_name="kit-sign-download",
        summary="서명자 — 교부 링크로 완료본 PDF",
        openapi_extra=_file("application/pdf", format="binary"),
    )
    def download(request: HttpRequest, token: str) -> HttpResponse:
        return _pdf(*signing.completed_bytes(token))
