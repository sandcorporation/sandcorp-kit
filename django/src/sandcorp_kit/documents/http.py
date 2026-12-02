"""문서 HTTP — `path("kit/documents/", include(documents_urls(<요청 → 주체>)))`.

| 길 | 뜻 |
|---|---|
| `POST documents` | 발행 `{type, key, data, ref?}` → 201 문서(렌더링 실패면 500 `render_failed`) |
| `GET documents` | 목록 `?type=&ref=` (`documents.read`) |
| `GET documents/<id>` | 문서 하나 |
| `GET documents/<id>/download` | 내려받기 서명 주소 `{url}` (발행한 문서만) |
| `POST documents/<id>/retry` | draft 문서 다시 그리기 (`documents.issue`) |
| `POST documents/<id>/void` | 무효 `{reason}` (`documents.void`) |

데이터 스냅숏(`data`)은 목록·상세에 싣지 않는다 — 금액·이름이 들어 있다. 필요하면 앱이 자기 화면에서
원본을 보인다.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping

from django.http import HttpRequest, JsonResponse
from django.urls import URLPattern, path
from django.views.decorators.http import require_GET, require_POST

from sandcorp_kit.core.errors import InvalidArgs
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.documents import service
from sandcorp_kit.documents.models import Document
from sandcorp_kit.documents.sign_http import sign_urls
from sandcorp_kit.perm.check import require

PrincipalOf = Callable[[HttpRequest], Principal]
_DUMPS = {"ensure_ascii": False}


def document_json(doc: Document) -> dict[str, object]:
    return {
        "id": doc.pk,
        "type": doc.type,
        "number": doc.number,
        "ref": doc.ref,
        "status": doc.status,
        "template_version": doc.template_version,
        "sha256": doc.sha256,
        "pages": doc.pages,
        "created_at": doc.created_at.isoformat(),
        "issued_at": None if doc.issued_at is None else doc.issued_at.isoformat(),
        "void_at": None if doc.void_at is None else doc.void_at.isoformat(),
        "void_reason": doc.void_reason,
        "render_error": doc.render_error,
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


def documents_urls(principal_of: PrincipalOf) -> list[URLPattern]:
    @require_POST
    def issue(request: HttpRequest) -> JsonResponse:
        who = principal_of(request)  # 본문보다 먼저 — 로그인 안 한 요청은 본문과 무관하게 401
        require(who, service.SCOPE_ISSUE)  # 스코프 없는 요청은 본문과 무관하게 403
        body = _body(request)
        doc = service.issue(
            who,
            _text(body, "type"),
            body.get("data"),
            key=_text(body, "key"),
            ref=_text(body, "ref", required=False),
        )
        return JsonResponse(document_json(doc), status=201, json_dumps_params=_DUMPS)

    @require_GET
    def listing(request: HttpRequest) -> JsonResponse:
        found = service.list_documents(
            principal_of(request),
            type=request.GET.get("type", ""),
            ref=request.GET.get("ref", ""),
        )
        return JsonResponse(
            {"documents": [document_json(d) for d in found]}, json_dumps_params=_DUMPS
        )

    @require_GET
    def detail(request: HttpRequest, document_id: str) -> JsonResponse:
        doc = service.get_document(principal_of(request), document_id)
        return JsonResponse(document_json(doc), json_dumps_params=_DUMPS)

    @require_GET
    def download(request: HttpRequest, document_id: str) -> JsonResponse:
        url = service.download_url(principal_of(request), document_id)
        return JsonResponse({"url": url}, json_dumps_params=_DUMPS)

    @require_POST
    def retry(request: HttpRequest, document_id: str) -> JsonResponse:
        doc = service.retry_render(principal_of(request), document_id)
        return JsonResponse(document_json(doc), json_dumps_params=_DUMPS)

    @require_POST
    def void(request: HttpRequest, document_id: str) -> JsonResponse:
        who = principal_of(request)
        require(who, service.SCOPE_VOID)
        doc = service.void(who, document_id, _text(_body(request), "reason"))
        return JsonResponse(document_json(doc), json_dumps_params=_DUMPS)

    return [
        path("documents", _by_method(issue, listing), name="kit-documents"),
        path("documents/<str:document_id>/download", download, name="kit-documents-download"),
        path("documents/<str:document_id>/retry", retry, name="kit-documents-retry"),
        path("documents/<str:document_id>/void", void, name="kit-documents-void"),
        path("documents/<str:document_id>", detail, name="kit-documents-detail"),
        *sign_urls(principal_of),
    ]


def _by_method(
    post: Callable[[HttpRequest], JsonResponse], get: Callable[[HttpRequest], JsonResponse]
) -> Callable[[HttpRequest], JsonResponse]:
    """같은 길에서 GET 은 목록, POST 는 발행."""

    def view(request: HttpRequest) -> JsonResponse:
        return post(request) if request.method == "POST" else get(request)

    return view
