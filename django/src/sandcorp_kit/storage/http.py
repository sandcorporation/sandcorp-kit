"""저장소 HTTP(spec/openapi/storage.yaml, `ninja` extra).

`api.add_router("kit/storage/", router(<요청 → 주체>))`.

| 길 | 뜻 |
|---|---|
| `POST uploads` | 시작 `{purpose, name, size, content_type, sha256, related?}` → 201 |
| `POST files/<id>/complete` | 검증 → ready(멱등) |
| `GET files/<id>` | 파일 |
| `GET files/<id>/download` | 서명된 GET 주소 `{url, expires_in}`(300초) |
| `DELETE files/<id>` | 지우기 → 204 |
| `GET·PUT o/<key>` | local·fake 어댑터의 서명 주소 끝점(서명만 본다 — 세션·토큰 없음) |

`o/<key>` 는 본문을 ninja 가 해석하지 않는다 — PUT 은 조각으로 읽고 GET 은 흘려 보낸다.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Annotated, Any

from django.http import HttpRequest, HttpResponse, StreamingHttpResponse
from django.http.response import HttpResponseBase
from django.utils.http import content_disposition_header
from ninja import Router
from ninja.responses import Status
from pydantic import (
    BeforeValidator,
    ConfigDict,
    Field,
    ValidationInfo,
    WithJsonSchema,
)

from sandcorp_kit.core.api import (
    TENANT_HEADER,
    JsonBody,
    KitIn,
    KitOut,
    PrincipalOf,
    errors,
    field_error,
    headers,
    kit_router,
    object_body,
    seal,
)
from sandcorp_kit.core.errors import NotFound
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.storage import service, signing, slots
from sandcorp_kit.storage.backends import CHUNK, ObjectMissing
from sandcorp_kit.storage.models import StoredFile
from sandcorp_kit.storage.served import ServedByDjango

_OBJECT = "o/{path:key}"
_BYTES = {"type": "string", "format": "binary"}


def _text(value: object, info: ValidationInfo) -> str:
    if not isinstance(value, str):
        raise field_error("required", f"{info.field_name} 이 필요하다")
    return value


def _filled(value: object, info: ValidationInfo) -> str:
    text = _text(value, info)
    if not text:
        raise field_error("required", f"{info.field_name} 이 필요하다")
    return text


def _integer(value: object, info: ValidationInfo) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise field_error("required", f"{info.field_name} 은 정수")
    return value


def _string(**schema: Any) -> WithJsonSchema:
    return WithJsonSchema({"type": "string", **schema})


# 크기·형식·해시·이름 규칙은 서비스가 본다(400 `upload_rejected`) — 여기선 있는지와 타입만.
_Purpose = Annotated[Any, BeforeValidator(_filled), _string()]
_Name = Annotated[Any, BeforeValidator(_filled), _string(maxLength=255)]
_Size = Annotated[Any, BeforeValidator(_integer), WithJsonSchema({"type": "integer", "minimum": 1})]
_Sha = Annotated[Any, BeforeValidator(_filled), _string(pattern="^[0-9a-f]{64}$")]
_Related = Annotated[Any, BeforeValidator(_text), _string()]


class KitStorageUploadIn(KitIn):
    model_config = ConfigDict(
        json_schema_extra={"required": ["purpose", "name", "size", "content_type", "sha256"]}
    )

    purpose: _Purpose = Field("", validate_default=True)
    name: _Name = Field("", validate_default=True)
    size: _Size = Field(None, validate_default=True)
    content_type: _Purpose = Field("", validate_default=True)
    sha256: _Sha = Field("", validate_default=True)
    related: _Related = ""


class KitStorageFile(KitOut):
    id: str
    name: str
    size: int
    content_type: str
    sha256: str
    purpose: str
    related: str
    status: Annotated[
        str, WithJsonSchema({"type": "string", "enum": list(StoredFile.Status.values)})
    ]
    created_at: Annotated[str, _string(format="date-time")]
    ready_at: Annotated[
        str | None, WithJsonSchema({"type": ["string", "null"], "format": "date-time"})
    ]


class KitStoragePut(KitOut):
    url: str
    method: Annotated[str, _string(enum=["PUT"])]
    headers: dict[str, str]


class KitStorageUpload(KitOut):
    file: KitStorageFile
    upload: KitStoragePut


class KitStorageUrl(KitOut):
    url: str
    expires_in: int


def file_json(stored: StoredFile) -> dict[str, object]:
    return {
        "id": stored.pk,
        "name": stored.name,
        "size": stored.size,
        "content_type": stored.content_type,
        "sha256": stored.sha256,
        "purpose": stored.purpose,
        "related": stored.related,
        "status": stored.status,
        "created_at": stored.created_at.isoformat(),
        "ready_at": None if stored.ready_at is None else stored.ready_at.isoformat(),
    }


def router(principal_of: PrincipalOf) -> Router:
    routes = kit_router("kit-storage")
    tenant = headers(TENANT_HEADER)

    def who(request: HttpRequest) -> Principal:
        return request.auth  # type: ignore[attr-defined, no-any-return]  # `auth` 결과

    @routes.post(
        "uploads",
        auth=principal_of,
        throttle=[],
        response={201: KitStorageUpload, **errors(400, 401, 403)},
        operation_id="beginUpload",
        url_name="kit-storage-begin",
        summary="올리기 시작 — 임시 키에 서명된 PUT 주소",
        openapi_extra=tenant,
    )
    def begin(
        request: HttpRequest, payload: JsonBody[KitStorageUploadIn] = object_body()
    ) -> Status[dict[str, object]]:
        upload = service.begin_upload(
            who(request),
            payload.purpose,
            name=payload.name,
            size=payload.size,
            content_type=payload.content_type,
            sha256=payload.sha256,
            related=payload.related,
        )
        put = {"url": upload.url, "method": upload.method, "headers": upload.headers}
        return Status(201, {"file": file_json(upload.file), "upload": put})

    @routes.post(
        "files/{file_id}/complete",
        auth=principal_of,
        throttle=[],
        response={200: KitStorageFile, **errors(401, 403, 404, 409)},
        operation_id="completeUpload",
        url_name="kit-storage-complete",
        summary="임시 객체를 검증해 불변 키로 옮기고 ready(멱등)",
        openapi_extra=tenant,
    )
    def complete(request: HttpRequest, file_id: str) -> dict[str, object]:
        return file_json(service.complete(who(request), file_id))

    @routes.get(
        "files/{file_id}",
        auth=principal_of,
        throttle=[],
        response={200: KitStorageFile, **errors(401, 403, 404)},
        operation_id="getFile",
        url_name="kit-storage-file",
        summary="파일",
        openapi_extra=tenant,
    )
    def detail(request: HttpRequest, file_id: str) -> dict[str, object]:
        return file_json(service.get_file(who(request), file_id))

    @routes.delete(
        "files/{file_id}",
        auth=principal_of,
        throttle=[],
        response={204: None, **errors(401, 403, 404)},
        operation_id="deleteFile",
        url_name="kit-storage-file",
        summary="지우기(상태 deleted, 객체 삭제)",
        openapi_extra=tenant,
    )
    def delete(request: HttpRequest, file_id: str) -> Status[None]:
        service.delete_file(who(request), file_id)
        return Status(204, None)

    @routes.get(
        "files/{file_id}/download",
        auth=principal_of,
        throttle=[],
        response={200: KitStorageUrl, **errors(401, 403, 404)},
        operation_id="downloadUrl",
        url_name="kit-storage-download",
        summary="서명된 GET 주소(ready 만)",
        openapi_extra=tenant,
    )
    def download(request: HttpRequest, file_id: str) -> dict[str, object]:
        url = service.download_url(who(request), file_id)
        return {"url": url, "expires_in": service.URL_EXPIRES}

    @routes.get(
        _OBJECT,
        auth=None,
        throttle=[],
        response={200: None, **errors(403, 404)},
        operation_id="signedGet",
        url_name="kit-storage-object",
        summary="local·fake 어댑터의 서명 GET 끝점 — 서명만 본다(세션·토큰 없음)",
        openapi_extra={
            "responses": {200: {"content": {"application/octet-stream": {"schema": _BYTES}}}}
        },
    )
    def get_object(request: HttpRequest, key: str) -> HttpResponseBase:
        backend, signed = _signed(request, key)
        try:
            chunks = backend.open(key)
        except ObjectMissing:
            raise NotFound("객체가 없다") from None
        response = StreamingHttpResponse(chunks, content_type="application/octet-stream")
        name = signed.filename or key.rsplit("/", 1)[-1]
        response["Content-Disposition"] = content_disposition_header(True, name) or "attachment"
        response["X-Content-Type-Options"] = "nosniff"
        response["Cache-Control"] = "private, no-store"
        return response

    @routes.put(
        _OBJECT,
        auth=None,
        throttle=[],
        response={200: None, **errors(403, 404)},
        operation_id="signedPut",
        url_name="kit-storage-object",
        summary="local·fake 어댑터의 서명 PUT 끝점 — 임시 키에만",
        openapi_extra={"requestBody": {"required": True, "content": {"*/*": {"schema": _BYTES}}}},
    )
    def put_object(request: HttpRequest, key: str) -> HttpResponse:
        backend, signed = _signed(request, key)
        if request.content_type != signed.content_type or _length(request) != signed.length:
            raise signing.BadSignature("형식·길이가 서명과 다르다")
        backend.put(key, _read_body(request, signed.length), signed.content_type)
        return HttpResponse(status=200)

    # 객체 길은 서명이 곧 입장권이라 CSRF 를 걸지 않는다.
    return seal(routes, exempt=(_OBJECT,))


def _served() -> ServedByDjango:
    backend = slots.backend.resolve()
    if not isinstance(backend, ServedByDjango):
        raise NotFound("이 저장소는 키트 뷰로 주고받지 않는다")
    return backend


def _signed(request: HttpRequest, key: str) -> tuple[ServedByDjango, signing.Signed]:
    """서명(메서드·키·만료·형식·길이·이름)만 본다 — 질의 전체가 서명 검증의 입력이다."""
    backend = _served()
    signed = signing.verify(backend.signing_key(), backend.account.id, key, request.GET.dict())
    if signed.method != request.method:
        raise signing.BadSignature("서명 주소가 맞지 않거나 만료됐다")
    return backend, signed


def _read_body(request: HttpRequest, length: int) -> Iterator[bytes]:
    left = length
    while left > 0:
        chunk = request.read(min(CHUNK, left))
        if not chunk:
            break
        left -= len(chunk)
        yield chunk
    if left != 0 or request.read(1):
        raise signing.BadSignature("본문 길이가 서명과 다르다")


def _length(request: HttpRequest) -> int:
    try:
        return int(request.headers.get("Content-Length", ""))
    except ValueError:
        return -1
