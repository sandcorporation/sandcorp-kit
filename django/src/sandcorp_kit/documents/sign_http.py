"""전자서명 HTTP — `documents_urls` 가 같은 접두 아래에 붙인다.

발행자(주체 필요):

| 길 | 뜻 |
|---|---|
| `POST documents/<id>/sign-requests` | 요청 `{signer_name, signer_contact}` → 201 |
| `GET documents/<id>/sign-requests` | 그 문서의 요청 목록 (`documents.read`) |
| `GET sign-requests/<id>` | 요청 하나(토큰·연락처 원문 없음) |
| `GET sign-requests/<id>/completed` | 완료본 내려받기 서명 주소 `{url}` |

서명자(로그인 없음 — 토큰이 곧 입장권, 모든 응답 `no-store`):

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

import json
from collections.abc import Callable, Mapping
from pathlib import Path

from django.http import HttpRequest, HttpResponse, JsonResponse
from django.urls import URLPattern, path
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

from sandcorp_kit.core.errors import InvalidArgs
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.documents import signing
from sandcorp_kit.documents.models import SignRequest
from sandcorp_kit.perm.check import require
from sandcorp_kit.privacy.masking import mask_name

PrincipalOf = Callable[[HttpRequest], Principal]
_DUMPS = {"ensure_ascii": False}
ACCESS_HEADER = "X-Sign-Access"
_PAGE = Path(__file__).resolve().parent / "builtin" / "sign_page.html"


def request_json(req: SignRequest) -> dict[str, object]:
    """발행자에게 보이는 요청 — 이름·연락처는 가린 힌트만(둘 다 secret), 토큰·해시·코드는 없다."""
    return {
        "id": req.pk,
        "document": req.document_id,
        "document_sha256": req.document_sha256,
        "document_revision": req.document_revision,
        "signer_name": mask_name(req.signer_name),
        "contact_kind": req.contact_kind,
        "contact_hint": signing.mask_contact(req.contact_kind, req.signer_contact),
        "status": req.status,
        "expires_at": req.expires_at.isoformat(),
        "created_at": req.created_at.isoformat(),
        "viewed_at": None if req.viewed_at is None else req.viewed_at.isoformat(),
        "decided_at": None if req.decided_at is None else req.decided_at.isoformat(),
        "completed": req.completed_file_id is not None,
        "completed_sha256": req.completed_sha256,
        "delivered_at": None if req.delivered_at is None else req.delivered_at.isoformat(),
    }


def _body(request: HttpRequest) -> dict[str, object]:
    try:
        value = json.loads(request.body or b"{}")
    except ValueError:
        raise InvalidArgs("JSON 본문이 필요하다") from None
    if not isinstance(value, dict):
        raise InvalidArgs("JSON 객체가 필요하다")
    return value


def _text(body: Mapping[str, object], name: str, *, required: bool = True) -> str:
    value = body.get(name, "")
    if not isinstance(value, str) or (required and not value):
        raise InvalidArgs(f"{name} 이 필요하다", fields={name: ["required"]})
    return value


def _private[R: HttpResponse](response: R) -> R:
    response["Cache-Control"] = "no-store"
    response["Referrer-Policy"] = "no-referrer"
    response["X-Robots-Tag"] = "noindex"
    return response


def _json(value: object) -> JsonResponse:
    return _private(JsonResponse(value, json_dumps_params=_DUMPS, safe=False))


def _client(request: HttpRequest) -> tuple[str, str]:
    """서명 증적에 남길 (접속 주소, UA) — 주소는 감사 `IP_STORAGE` 형식 그대로."""
    from sandcorp_kit.audit.ip import client_ip, store

    return store(client_ip(request)), request.headers.get("User-Agent", "")[:255]


def _pdf(data: bytes, name: str) -> HttpResponse:
    response = HttpResponse(data, content_type="application/pdf")
    response["Content-Disposition"] = f'inline; filename="{name}"'
    response["X-Content-Type-Options"] = "nosniff"
    return _private(response)


def sign_urls(principal_of: PrincipalOf) -> list[URLPattern]:
    # --- 발행자 ---

    @require_POST
    def create(request: HttpRequest, document_id: str) -> JsonResponse:
        who = principal_of(request)
        require(who, signing.SCOPE_SIGN)
        body = _body(request)
        days = body.get("ttl_days")
        if days is not None and (not isinstance(days, int) or isinstance(days, bool)):
            raise InvalidArgs("유효 기간은 정수", fields={"ttl_days": ["invalid"]})
        req = signing.request_signature(
            who,
            document_id,
            signer_name=_text(body, "signer_name"),
            signer_contact=_text(body, "signer_contact"),
            ttl_days=days,
        )
        return JsonResponse(request_json(req), status=201, json_dumps_params=_DUMPS)

    @require_GET
    def listing(request: HttpRequest, document_id: str) -> JsonResponse:
        found = signing.list_requests(principal_of(request), document_id)
        return JsonResponse(
            {"sign_requests": [request_json(r) for r in found]}, json_dumps_params=_DUMPS
        )

    @require_GET
    def detail(request: HttpRequest, request_id: str) -> JsonResponse:
        req = signing.get_request(principal_of(request), request_id)
        return JsonResponse(request_json(req), json_dumps_params=_DUMPS)

    @require_GET
    def completed(request: HttpRequest, request_id: str) -> JsonResponse:
        url = signing.completed_url(principal_of(request), request_id)
        return JsonResponse({"url": url}, json_dumps_params=_DUMPS)

    # --- 서명자 ---

    @csrf_exempt
    @require_GET
    def info(request: HttpRequest, token: str) -> JsonResponse:
        got = signing.link_info(token)
        return _json(
            {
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
        )

    @csrf_exempt
    @require_POST
    def code(request: HttpRequest, token: str) -> JsonResponse:
        sent = signing.send_code(token)
        return _json({"expires_at": sent.expires_at.isoformat(), "remaining": sent.remaining})

    @csrf_exempt
    @require_POST
    def verify(request: HttpRequest, token: str) -> JsonResponse:
        granted = signing.verify_code(token, _text(_body(request), "code"))
        return _json({"access": granted.token, "expires_at": granted.expires_at.isoformat()})

    @csrf_exempt
    @require_GET
    def document(request: HttpRequest, token: str) -> HttpResponse:
        data = signing.serve_document(token, request.headers.get(ACCESS_HEADER, ""))
        return _pdf(data, "document.pdf")

    @csrf_exempt
    @require_POST
    def sign(request: HttpRequest, token: str) -> JsonResponse:
        body = _body(request)
        address, agent = _client(request)
        done = signing.sign(
            token,
            request.headers.get(ACCESS_HEADER, ""),
            method=_text(body, "method"),
            consent_accepted=body.get("consent"),
            consent_version=_text(body, "consent_version"),
            image=_text(body, "image", required=False),
            typed_name=_text(body, "typed_name", required=False),
            ip=address,
            user_agent=agent,
        )
        return _json(
            {
                "request": done.request,
                "signed_at": done.signed_at.isoformat(),
                "completed": done.completed,
            }
        )

    @csrf_exempt
    @require_POST
    def decline(request: HttpRequest, token: str) -> JsonResponse:
        signing.decline(token, request.headers.get(ACCESS_HEADER, ""))
        return _json({"status": "declined"})

    @csrf_exempt
    @require_GET
    def page(request: HttpRequest, token: str) -> HttpResponse:
        signing.link_info(token)  # 모양·해시·만료를 먼저 — 틀린 링크는 화면도 없다
        response = HttpResponse(_PAGE.read_text(encoding="utf-8"), content_type="text/html")
        response["Content-Security-Policy"] = (
            "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
            "img-src 'self' data: blob:; connect-src 'self'; frame-src blob:; object-src 'none'; "
            "base-uri 'none'; form-action 'none'"
        )
        return _private(response)

    @csrf_exempt
    @require_GET
    def download(request: HttpRequest, token: str) -> HttpResponse:
        data, name = signing.completed_bytes(token)
        return _pdf(data, name)

    return [
        path("documents/<str:document_id>/sign-requests", _by_method(create, listing)),
        path("sign-requests/<str:request_id>/completed", completed, name="kit-sign-completed"),
        path("sign-requests/<str:request_id>", detail, name="kit-sign-request"),
        path("sign/<str:token>/code", code, name="kit-sign-code"),
        path("sign/<str:token>/verify", verify, name="kit-sign-verify"),
        path("sign/<str:token>/document", document, name="kit-sign-document"),
        path("sign/<str:token>/sign", sign, name="kit-sign-sign"),
        path("sign/<str:token>/decline", decline, name="kit-sign-decline"),
        path("sign/<str:token>/page", page, name="kit-sign-page"),
        path("sign/<str:token>", info, name="kit-sign-info"),
        path("completed/<str:token>", download, name="kit-sign-download"),
    ]


def _by_method[A: Callable[..., HttpResponse]](post: A, get: A) -> A:
    """같은 길에서 GET 은 목록, POST 는 요청."""

    def view(request: HttpRequest, *args: object, **kwargs: object) -> HttpResponse:
        return (
            post(request, *args, **kwargs)
            if request.method == "POST"
            else get(request, *args, **kwargs)
        )

    return view  # type: ignore[return-value]
