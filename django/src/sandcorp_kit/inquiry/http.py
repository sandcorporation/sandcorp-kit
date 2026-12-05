"""문의 HTTP(spec/openapi/inquiry.yaml, `ninja` extra).

`api.add_router("kit/inquiry/", router(<요청 → 주체>))`.

| 길 | 뜻 |
|---|---|
| `POST submit/` | 접수(익명 허용) `{name, email?, phone?, contact?, body, kind?, …}` → 201 · 429 |
| `GET ` | 관리 목록(`ListSpec`) — `inquiry.read`, 연락처 필드는 `inquiry.read_contact` |
| `GET <id>` | 상세 한 건 — 목록과 같은 필드·마스킹 → 200 · 404 |
| `POST <id>/answer` | 처리 표시 `open → answered` — `inquiry.handle` → 200 · 404 · 409 |
| `POST <id>/close` | 닫기 `open`·`answered → closed` — `inquiry.handle` → 200 · 404 · 409 |
| `POST <id>/reply` | 처리+메일 답장 `{body, idempotency_key}` — `inquiry.handle` → 200·404·409·501|

접수 응답은 접수 번호를 주지 않는다(익명이 번호로 다른 접수를 더듬지 못하게). 세션 쿠키가 실린
요청은 CSRF 를 지나야 하고 못 지나면 403 이다(익명으로 떨어뜨려 받지 않는다).
`<id>` 로 시작하는 네 길은 끝 빗금이 있어도 된다.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Annotated, Any, Literal

from django.conf import settings
from django.core.serializers.json import DjangoJSONEncoder
from django.http import HttpRequest, HttpResponse
from django.middleware.csrf import CsrfViewMiddleware
from ninja import Router
from ninja.responses import Status
from pydantic import BeforeValidator, ConfigDict, Field, WithJsonSchema
from pydantic.json_schema import SkipJsonSchema

from sandcorp_kit.audit.ip import client_ip
from sandcorp_kit.core.api import (
    TENANT_HEADER,
    JsonBody,
    KitCoreError,
    KitIn,
    KitOut,
    PrincipalOf,
    errors,
    headers,
    kit_router,
    object_body,
    reject_unknown_query,
    seal,
)
from sandcorp_kit.core.errors import InvalidFilter, NotPermitted
from sandcorp_kit.core.listing import INVALID_QUERY_MESSAGE, query_params
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.core.tenancy import request_principal
from sandcorp_kit.inquiry import conf, lists, reply_status
from sandcorp_kit.inquiry.models import SCOPE_HANDLE, SCOPE_READ, Inquiry
from sandcorp_kit.inquiry.service import Submission, answer, close, reply, submit
from sandcorp_kit.perm.check import require

# 본문에 올 수 없는 이름 — honeypot 칸이 찬 요청을 본문 Schema 에 알린다(칸 이름은 설정값이다).
_TRAPPED = "\0trapped"

_DateTime = Annotated[str, Field(json_schema_extra={"format": "date-time"})]
_NullableDateTime = Annotated[
    str | None, WithJsonSchema({"type": ["string", "null"], "format": "date-time"})
]
_Status = Annotated[str, WithJsonSchema({"type": "string", "enum": list(Inquiry.Status.values)})]
_HandledStatus = Annotated[
    str,
    WithJsonSchema(
        {"type": "string", "enum": [Inquiry.Status.ANSWERED.value, Inquiry.Status.CLOSED.value]}
    ),
]
_ReplyStatus = Annotated[str, WithJsonSchema({"type": "string", "enum": list(reply_status.ALL)})]


def _submission_doc(schema: dict[str, Any]) -> None:
    schema["required"] = ["name", "body"]
    schema["properties"][conf.honeypot_field()] = {
        "type": "string",
        "description": "honeypot 칸 — 비어 있지 않으면 저장 없이 정상과 같은 201",
    }


class KitInquirySubmissionIn(KitIn):
    """칸 검사(빈 값·길이·형식)는 서비스가 한다. 여기서는 모르는 키와 문자열 아닌 값만 거른다."""

    model_config = ConfigDict(extra="forbid", json_schema_extra=_submission_doc)

    name: str = ""
    email: str = ""
    phone: str = ""
    contact: str = ""
    body: str = ""
    kind: str = ""
    trapped: SkipJsonSchema[bool] = Field(
        default=False, alias="\0trapped"
    )  # `_TRAPPED` — mypy 는 리터럴만 받는다


def _trap(value: dict[str, Any]) -> dict[str, Any]:
    """honeypot 이 차 있으면 나머지를 검사하지 않는다 — 봇은 입력 오류로 알아채지 못한다."""
    name = conf.honeypot_field()
    if value.get(name):
        return {_TRAPPED: True}
    rest = {key: item for key, item in value.items() if key != name}
    if _TRAPPED in rest:  # 클라이언트가 보낸 것은 모르는 키다
        rest["trapped"] = rest.pop(_TRAPPED)
    return rest


_Submission = Annotated[KitInquirySubmissionIn, BeforeValidator(_trap)]


class KitInquiryReplyIn(KitIn):
    model_config = ConfigDict(
        extra="forbid", json_schema_extra={"required": ["body", "idempotency_key"]}
    )

    body: str = ""
    idempotency_key: str = ""


class KitInquiryReceived(KitOut):
    status: Literal["received"]


class KitInquiryItem(KitOut):
    id: str
    kind: str
    status: _Status
    received_at: _DateTime
    answered_at: _NullableDateTime
    closed_at: _NullableDateTime
    handled_by: str
    submitter_sub: str
    body: str
    reply_status: _ReplyStatus
    # `inquiry.read_contact` 가 없으면 키째 빠진다.
    name: str = ""
    email: str = ""
    phone: str = ""
    contact: str = ""


class KitInquiryPage(KitOut):
    items: list[KitInquiryItem]
    total: int
    page: int
    page_size: int


class KitInquiryHandled(KitOut):
    """처리 응답 — 상태·시각·처리자뿐(이름·연락처·본문은 없다)."""

    id: str
    status: _HandledStatus
    answered_at: _NullableDateTime
    closed_at: _NullableDateTime
    handled_by: str


class KitInquiryReplied(KitInquiryHandled):
    """`answer` 응답에 메일 상태를 더한다(받는 주소·본문은 없다)."""

    reply_message_id: int
    reply_status: _ReplyStatus


def _plain(request: HttpRequest) -> HttpResponse:
    return HttpResponse()


def session_csrf(request: HttpRequest) -> bool:
    """세션 쿠키가 실린 요청만 CSRF 를 검사한다 — 쿠키 없는 익명 접수는 검사할 것이 없다.

    접수의 `auth=` 라서 본문보다 먼저 돌고, 지나면 늘 참이다(거짓이면 ninja 가 401 을 낸다)."""
    if settings.SESSION_COOKIE_NAME in request.COOKIES:
        refused = CsrfViewMiddleware(_plain).process_view(request, _plain, (), {})
        if refused is not None:
            raise NotPermitted("CSRF 검사를 지나지 못했다", code="csrf_failed")
    return True


def _wire(value: object) -> Any:
    """시각을 지금의 문자열 형식(`…Z`·밀리초)으로 바꾼 JSON 값."""
    return json.loads(json.dumps(value, cls=DjangoJSONEncoder))


def _handled(row: Inquiry) -> dict[str, object]:
    return {
        "id": row.pk,
        "status": row.status,
        "answered_at": row.answered_at,
        "closed_at": row.closed_at,
        "handled_by": row.handled_by,
    }


def router(principal_of: PrincipalOf) -> Router:
    routes = kit_router("kit-inquiry")

    def who(request: HttpRequest) -> Principal:
        return request.auth  # type: ignore[attr-defined, no-any-return]  # `auth` 결과

    def scoped(scope: str) -> Callable[[HttpRequest], Principal]:
        """입력보다 먼저 — 입력 오류가 스코프 없음을 가리지 않는다."""

        def authorize(request: HttpRequest) -> Principal:
            principal = principal_of(request)
            require(principal, scope)
            return principal

        return authorize

    reader = scoped(SCOPE_READ)
    handler = scoped(SCOPE_HANDLE)

    # `submit/` 은 `{inquiry_id}` 보다 먼저 등록한다.
    @routes.post(
        "submit/",
        auth=session_csrf,
        throttle=[],
        response={201: KitInquiryReceived, **errors(400, 403, 429)},
        operation_id="submitInquiry",
        url_name="kit-inquiry-submit",
        summary="문의 접수",
        openapi_extra=headers(TENANT_HEADER),
    )
    def submit_inquiry(
        request: HttpRequest, payload: JsonBody[_Submission] = object_body()
    ) -> Status[dict[str, str]]:
        if payload.trapped:
            data = Submission(name="", body="", honeypot="x")
        else:
            data = Submission(
                name=payload.name,
                email=payload.email,
                phone=payload.phone,
                contact=payload.contact,
                body=payload.body,
                kind=payload.kind,
            )
        submit(data, ip=client_ip(request), principal=request_principal(request))
        return Status(201, {"status": "received"})

    @routes.get(
        "",
        auth=reader,
        throttle=[],
        response={200: KitInquiryPage, **errors(400, 401, 403)},
        operation_id="listInquiries",
        url_name="kit-inquiry-list",
        summary="문의 관리 목록(최신순)",
        openapi_extra=headers(TENANT_HEADER),
    )
    def list_inquiries(request: HttpRequest) -> Any:
        # 질의는 목록 규약의 동적 문법이라 서비스 파서가 읽는다.
        params = query_params(request)
        if "q" in params:  # 본문(봉인) 검색은 없다 — 빈 결과가 아니라 거부
            raise InvalidFilter(INVALID_QUERY_MESSAGE, fields={"q": ["invalid_filter"]})
        return _wire(lists.run(who(request), params))

    def either_slash(
        method: Callable[..., Any], path: str, url_name: str, **options: Any
    ) -> Callable[[Callable[[], Callable[..., Any]]], None]:
        """끝 빗금이 없어도 있어도 되는 길. 빗금 쪽은 문서에서 감춘다.

        두 길은 **서로 다른 함수**여야 한다(`seal` 이 함수에 딸린 연산에 CSRF 를 건다) —
        그래서 연산 함수를 만드는 함수를 받는다."""

        def register(make: Callable[[], Callable[..., Any]]) -> None:
            method(path, url_name=url_name, **options)(make())
            method(f"{path}/", url_name=f"{url_name}-slash", include_in_schema=False, **options)(
                make()
            )

        return register

    @either_slash(
        routes.get,
        "{inquiry_id}",
        "kit-inquiry-detail",
        auth=reader,
        throttle=[],
        response={200: KitInquiryItem, **errors(400, 401, 403, 404)},
        operation_id="getInquiry",
        summary="문의 상세 한 건",
        openapi_extra=headers(TENANT_HEADER),
    )
    def _detail() -> Callable[..., Any]:
        def get_inquiry(request: HttpRequest, inquiry_id: str) -> Any:
            reject_unknown_query(request, ())  # 상세는 질의 값이 없다
            return _wire(lists.detail(who(request), inquiry_id))

        return get_inquiry

    def handle(edge: str, act: Callable[[Principal, str], Inquiry], summary: str) -> None:
        @either_slash(
            routes.post,
            f"{{inquiry_id}}/{edge}",
            f"kit-inquiry-{edge}",
            auth=principal_of,  # 스코프는 서비스가 본다
            throttle=[],
            response={200: KitInquiryHandled, **errors(401, 403, 404, 409)},
            operation_id=f"{edge}Inquiry",
            summary=summary,
            openapi_extra=headers(TENANT_HEADER),
        )
        def _make() -> Callable[..., Any]:
            def handle_inquiry(request: HttpRequest, inquiry_id: str) -> Any:
                return _wire(_handled(act(who(request), inquiry_id)))

            return handle_inquiry

    handle("answer", answer, "처리 표시(`open → answered`)")
    handle("close", close, "닫기(`open`·`answered → closed`)")

    @either_slash(
        routes.post,
        "{inquiry_id}/reply",
        "kit-inquiry-reply",
        auth=handler,
        throttle=[],
        response={
            200: KitInquiryReplied,
            **errors(400, 401, 403, 404, 409, 500),
            501: KitCoreError,
        },
        operation_id="replyInquiry",
        summary="메일 답장 한 통 + 처리 표시",
        openapi_extra=headers(TENANT_HEADER),
    )
    def _reply() -> Callable[..., Any]:
        def reply_inquiry(
            request: HttpRequest,
            inquiry_id: str,
            payload: JsonBody[KitInquiryReplyIn] = object_body(),
        ) -> Any:
            result = reply(
                who(request), inquiry_id, payload.body, idempotency_key=payload.idempotency_key
            )
            return _wire(
                {
                    **_handled(result.inquiry),
                    "reply_message_id": result.message.pk,
                    "reply_status": reply_status.of(result.message.status),
                }
            )

        return reply_inquiry

    return seal(routes, exempt=("submit/",), non_atomic=("submit/",))
