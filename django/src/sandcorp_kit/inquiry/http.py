"""문의 HTTP — `path("kit/inquiry/", include(inquiry_urls(<요청 → 주체>)))`.

| 길 | 뜻 |
|---|---|
| `POST submit/` | 접수(익명 허용) `{name, email?, phone?, contact?, body, kind?, …}` → 201 · 429 |
| `GET ` | 관리 목록(`ListSpec`) — `inquiry.read`, 연락처 필드는 `inquiry.read_contact` |
| `GET <id>/` | 상세 한 건 — 목록과 같은 필드·마스킹 → 200 · 404 |
| `POST <id>/answer` | 처리 표시 `open → answered` — `inquiry.handle` → 200 · 404 · 409 |
| `POST <id>/close` | 닫기 `open`·`answered → closed` — `inquiry.handle` → 200 · 404 · 409 |
| `POST <id>/reply` | 처리+메일 답장 `{body, idempotency_key}` — `inquiry.handle` → 200·404·409·501|

접수 응답은 접수 번호를 주지 않는다(익명이 번호로 다른 접수를 더듬지 못하게). 세션 쿠키가 실린
요청은 CSRF 를 지나야 하고 못 지나면 403 이다(익명으로 떨어뜨려 받지 않는다).
"""

from __future__ import annotations

import json
from collections.abc import Callable

from django.conf import settings
from django.db.transaction import non_atomic_requests
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.middleware.csrf import CsrfViewMiddleware
from django.urls import URLPattern, path, re_path
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

from sandcorp_kit.audit.ip import client_ip
from sandcorp_kit.core.errors import InvalidArgs, InvalidFilter, NotPermitted
from sandcorp_kit.core.listing import INVALID_QUERY_MESSAGE, query_params
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.core.tenancy import request_principal
from sandcorp_kit.inquiry import conf, lists, reply_status
from sandcorp_kit.inquiry.models import SCOPE_HANDLE, SCOPE_READ, Inquiry
from sandcorp_kit.inquiry.service import Replied, Submission, answer, close, reply, submit
from sandcorp_kit.perm.check import require

PrincipalOf = Callable[[HttpRequest], Principal]
_FIELDS = ("name", "email", "phone", "contact", "body", "kind")


def _plain(request: HttpRequest) -> HttpResponse:
    return HttpResponse()


def session_csrf(request: HttpRequest) -> None:
    """세션 쿠키가 실린 요청만 CSRF 를 검사한다 — 쿠키 없는 익명 접수는 검사할 것이 없다."""
    if settings.SESSION_COOKIE_NAME not in request.COOKIES:
        return
    refused = CsrfViewMiddleware(_plain).process_view(request, _plain, (), {})
    if refused is not None:
        raise NotPermitted("CSRF 검사를 지나지 못했다", code="csrf_failed")


def _submission(request: HttpRequest) -> Submission:
    try:
        body = json.loads(request.body or b"{}")
    except ValueError:
        raise InvalidArgs("JSON 본문이 필요하다") from None
    if not isinstance(body, dict):
        raise InvalidArgs("JSON 객체가 필요하다")
    trap = conf.honeypot_field()
    if body.get(trap):  # 값이 무엇이든 비어 있지 않으면 찬 것 — 봇은 입력 오류로 알아채지 못한다
        return Submission(name="", body="", honeypot="x")
    unknown = {key: ["not_allowed"] for key in body.keys() - {*_FIELDS, trap}}
    wrong = {key: ["invalid"] for key in _FIELDS if not isinstance(body.get(key, ""), str)}
    if unknown or wrong:
        raise InvalidArgs("요청 본문이 틀렸다", fields={**unknown, **wrong})
    return Submission(**{key: body.get(key, "") for key in _FIELDS})


def _handled_body(row: Inquiry) -> dict[str, object]:
    return {
        "id": row.pk,
        "status": row.status,
        "answered_at": row.answered_at,
        "closed_at": row.closed_at,
        "handled_by": row.handled_by,
    }


def _handled(row: Inquiry) -> JsonResponse:
    """처리 응답 — 상태·시각·처리자뿐(이름·연락처·본문은 없다)."""
    return JsonResponse(_handled_body(row))


def _reply_input(request: HttpRequest) -> tuple[str, str]:
    try:
        data = json.loads(request.body or b"{}")
    except ValueError:
        raise InvalidArgs("JSON 본문이 필요하다") from None
    if not isinstance(data, dict):
        raise InvalidArgs("JSON 객체가 필요하다")
    unknown = {key: ["not_allowed"] for key in data.keys() - {"body", "idempotency_key"}}
    wrong = {
        key: ["invalid"]
        for key in ("body", "idempotency_key")
        if not isinstance(data.get(key, ""), str)
    }
    if unknown or wrong:
        raise InvalidArgs("요청 본문이 틀렸다", fields={**unknown, **wrong})
    return data.get("body", ""), data.get("idempotency_key", "")


def _replied(result: Replied) -> JsonResponse:
    """답장 응답 — `answer` 응답에 메일 상태를 더한다(받는 주소·본문은 없다)."""
    return JsonResponse(
        {
            **_handled_body(result.inquiry),
            "reply_message_id": result.message.pk,
            "reply_status": reply_status.of(result.message.status),
        }
    )


def inquiry_urls(principal_of: PrincipalOf) -> list[URLPattern]:
    @non_atomic_requests  # 시도 셈이 자동 커밋이어야 한다 — `ATOMIC_REQUESTS` 앱에서도 돈다
    @csrf_exempt  # 세션 쿠키가 있을 때만 `session_csrf` 가 직접 검사한다
    @require_POST
    def submit_view(request: HttpRequest) -> JsonResponse:
        session_csrf(request)
        submit(_submission(request), ip=client_ip(request), principal=request_principal(request))
        return JsonResponse({"status": "received"}, status=201)

    @require_GET
    def list_view(request: HttpRequest) -> JsonResponse:
        who = principal_of(request)
        require(who, SCOPE_READ)
        params = query_params(request)
        if "q" in params:  # 본문(봉인) 검색은 없다 — 빈 결과가 아니라 거부
            raise InvalidFilter(INVALID_QUERY_MESSAGE, fields={"q": ["invalid_filter"]})
        return JsonResponse(lists.run(who, params), json_dumps_params={"ensure_ascii": False})

    @require_GET
    def detail_view(request: HttpRequest, inquiry_id: str) -> JsonResponse:
        who = principal_of(request)
        require(who, SCOPE_READ)
        if request.GET:  # 상세는 질의 값이 없다
            raise InvalidFilter(
                INVALID_QUERY_MESSAGE, fields={key: ["invalid_filter"] for key in request.GET}
            )
        return JsonResponse(
            lists.detail(who, inquiry_id), json_dumps_params={"ensure_ascii": False}
        )

    @require_POST
    def answer_view(request: HttpRequest, inquiry_id: str) -> JsonResponse:
        return _handled(answer(principal_of(request), inquiry_id))

    @require_POST
    def close_view(request: HttpRequest, inquiry_id: str) -> JsonResponse:
        return _handled(close(principal_of(request), inquiry_id))

    @require_POST
    def reply_view(request: HttpRequest, inquiry_id: str) -> JsonResponse:
        who = principal_of(request)
        require(who, SCOPE_HANDLE)  # 권한이 먼저 — 입력 오류가 스코프 없음을 가리지 않는다
        body, key = _reply_input(request)
        return _replied(reply(who, inquiry_id, body, idempotency_key=key))

    return [
        path("submit/", submit_view, name="kit-inquiry-submit"),
        path("", list_view, name="kit-inquiry-list"),
        re_path(r"^(?P<inquiry_id>[^/]+)/?$", detail_view, name="kit-inquiry-detail"),
        re_path(r"^(?P<inquiry_id>[^/]+)/answer/?$", answer_view, name="kit-inquiry-answer"),
        re_path(r"^(?P<inquiry_id>[^/]+)/close/?$", close_view, name="kit-inquiry-close"),
        re_path(r"^(?P<inquiry_id>[^/]+)/reply/?$", reply_view, name="kit-inquiry-reply"),
    ]
