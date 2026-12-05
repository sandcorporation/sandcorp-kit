"""문서·전자서명 HTTP(spec/openapi/documents.yaml, `ninja` extra).

`api.add_router("kit/documents/", router(<요청 → 주체>))`. 서명 길(`sign_http`)도 이 Router 에 있다.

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

from collections.abc import Callable
from typing import Annotated, Any

from django.http import HttpRequest
from ninja import Query, Router, Schema
from ninja.responses import Status
from pydantic import ConfigDict, Field, WithJsonSchema

from sandcorp_kit.core.api import (
    TENANT_HEADER,
    JsonBody,
    KitIn,
    KitOut,
    PrincipalOf,
    errors,
    headers,
    kit_router,
    object_body,
    seal,
)
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.documents import service, sign_http
from sandcorp_kit.documents.schemas import (
    DateTime,
    DocumentStatus,
    Filled,
    NullableDateTime,
    Text,
    string,
)
from sandcorp_kit.documents.serialize import document_json
from sandcorp_kit.perm.check import require

_Data = Annotated[Any, WithJsonSchema({"type": "object", "maxProperties": 256})]
_Type = Annotated[Any, Filled, string()]
_Key = Annotated[Any, Filled, string(maxLength=191)]
_Ref = Annotated[Any, Text, string(maxLength=191)]
_Reason = Annotated[Any, Filled, string(maxLength=200)]


class KitDocumentIssueIn(KitIn):
    model_config = ConfigDict(json_schema_extra={"required": ["type", "key", "data"]})

    type: _Type = Field("", validate_default=True)
    key: _Key = Field("", validate_default=True)
    ref: _Ref = ""
    data: _Data = None  # 모양은 템플릿마다 다르다 — 서비스가 검사한다


class KitDocumentVoidIn(KitIn):
    model_config = ConfigDict(json_schema_extra={"required": ["reason"]})

    reason: _Reason = Field("", validate_default=True)


class KitDocumentsQuery(Schema):
    type: str = ""
    ref: str = ""


class KitDocument(KitOut):
    id: str
    type: str
    number: str
    ref: str
    status: DocumentStatus
    template_version: int
    sha256: str
    pages: int
    created_at: DateTime
    issued_at: NullableDateTime
    void_at: NullableDateTime
    void_reason: str
    render_error: str


class KitDocumentList(KitOut):
    documents: list[KitDocument]


class KitDocumentUrl(KitOut):
    url: str


def router(principal_of: PrincipalOf) -> Router:
    routes = kit_router("kit-documents")
    tenant = headers(TENANT_HEADER)

    def who(request: HttpRequest) -> Principal:
        return request.auth  # type: ignore[attr-defined, no-any-return]  # `auth` 결과

    def scoped(scope: str) -> Callable[[HttpRequest], Principal]:
        """본문보다 먼저 — 로그인 안 한 요청은 401, 스코프 없는 요청은 본문과 무관하게 403."""

        def authorize(request: HttpRequest) -> Principal:
            principal = principal_of(request)
            require(principal, scope)
            return principal

        return authorize

    @routes.post(
        "documents",
        auth=scoped(service.SCOPE_ISSUE),
        throttle=[],
        response={201: KitDocument, **errors(400, 401, 403, 404, 409, 500)},
        operation_id="issueDocument",
        url_name="kit-documents",
        summary="발행 — 번호를 받고 PDF 를 만든다",
        openapi_extra=tenant,
    )
    def issue(
        request: HttpRequest, payload: JsonBody[KitDocumentIssueIn] = object_body()
    ) -> Status[dict[str, object]]:
        doc = service.issue(
            who(request), payload.type, payload.data, key=payload.key, ref=payload.ref
        )
        return Status(201, document_json(doc))

    @routes.get(
        "documents",
        auth=principal_of,
        throttle=[],
        response={200: KitDocumentList, **errors(401, 403)},
        operation_id="listDocuments",
        url_name="kit-documents",
        summary="목록",
        openapi_extra=tenant,
    )
    def listing(request: HttpRequest, query: Query[KitDocumentsQuery]) -> dict[str, object]:
        found = service.list_documents(who(request), type=query.type, ref=query.ref)
        return {"documents": [document_json(d) for d in found]}

    @routes.get(
        "documents/{document_id}",
        auth=principal_of,
        throttle=[],
        response={200: KitDocument, **errors(401, 403, 404)},
        operation_id="getDocument",
        url_name="kit-documents-detail",
        summary="문서 하나",
        openapi_extra=tenant,
    )
    def detail(request: HttpRequest, document_id: str) -> dict[str, object]:
        return document_json(service.get_document(who(request), document_id))

    @routes.get(
        "documents/{document_id}/download",
        auth=principal_of,
        throttle=[],
        response={200: KitDocumentUrl, **errors(401, 403, 404, 409)},
        operation_id="downloadDocument",
        url_name="kit-documents-download",
        summary="내려받기 서명 주소 — 발행한 문서만",
        openapi_extra=tenant,
    )
    def download(request: HttpRequest, document_id: str) -> dict[str, object]:
        return {"url": service.download_url(who(request), document_id)}

    @routes.post(
        "documents/{document_id}/retry",
        auth=principal_of,
        throttle=[],
        response={200: KitDocument, **errors(401, 403, 404, 409, 500)},
        operation_id="retryDocument",
        url_name="kit-documents-retry",
        summary="다시 그리기 — draft 문서의 PDF 를 만든다",
        openapi_extra=tenant,
    )
    def retry(request: HttpRequest, document_id: str) -> dict[str, object]:
        return document_json(service.retry_render(who(request), document_id))

    @routes.post(
        "documents/{document_id}/void",
        auth=scoped(service.SCOPE_VOID),
        throttle=[],
        response={200: KitDocument, **errors(400, 401, 403, 404, 409)},
        operation_id="voidDocument",
        url_name="kit-documents-void",
        summary="무효 — 번호는 남고 다시 쓰이지 않는다",
        openapi_extra=tenant,
    )
    def void(
        request: HttpRequest, document_id: str, payload: JsonBody[KitDocumentVoidIn] = object_body()
    ) -> dict[str, object]:
        return document_json(service.void(who(request), document_id, payload.reason))

    sign_http.add_operations(routes, principal_of)
    return seal(routes, exempt=sign_http.SIGNER_PATHS)
