"""저장소 HTTP — `path("kit/storage/", include(storage_urls(<요청 → 주체>)))`.

| 길 | 뜻 |
|---|---|
| `POST uploads` | 시작 `{purpose, name, size, content_type, sha256, related?}` → 201 |
| `POST files/<id>/complete` | 검증 → ready(멱등) |
| `GET files/<id>` | 파일 |
| `GET files/<id>/download` | 서명된 GET 주소 `{url, expires_in}`(300초) |
| `DELETE files/<id>` | 지우기 → 204 |
| `GET·PUT o/<key>` | local·fake 어댑터의 서명 주소 끝점(서명만 본다 — 세션·토큰 없음) |
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator

from django.http import HttpRequest, HttpResponse, JsonResponse, StreamingHttpResponse
from django.http.response import HttpResponseBase
from django.urls import URLPattern, path
from django.utils.http import content_disposition_header
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from sandcorp_kit.core.errors import InvalidArgs, NotFound
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.storage import service, signing, slots
from sandcorp_kit.storage.backends import CHUNK, ObjectMissing
from sandcorp_kit.storage.models import StoredFile
from sandcorp_kit.storage.served import ServedByDjango

PrincipalOf = Callable[[HttpRequest], Principal]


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


_DUMPS = {"ensure_ascii": False}


def _json(value: dict[str, object]) -> JsonResponse:
    return JsonResponse(value, json_dumps_params=_DUMPS)


def _body(request: HttpRequest) -> dict[str, object]:
    try:
        value = json.loads(request.body or b"{}")
    except ValueError:
        raise InvalidArgs("JSON 본문이 필요하다") from None
    if not isinstance(value, dict):
        raise InvalidArgs("JSON 객체가 필요하다")
    return value


def _text(body: dict[str, object], name: str, *, required: bool = True) -> str:
    value = body.get(name, "")
    if not isinstance(value, str) or (required and not value):
        raise InvalidArgs(f"{name} 이 필요하다", fields={name: ["required"]})
    return value


def _int(body: dict[str, object], name: str) -> int:
    value = body.get(name)
    if not isinstance(value, int) or isinstance(value, bool):
        raise InvalidArgs(f"{name} 은 정수", fields={name: ["required"]})
    return value


def storage_urls(principal_of: PrincipalOf) -> list[URLPattern]:
    @require_POST
    def begin(request: HttpRequest) -> JsonResponse:
        principal = principal_of(request)
        body = _body(request)
        upload = service.begin_upload(
            principal,
            _text(body, "purpose"),
            name=_text(body, "name"),
            size=_int(body, "size"),
            content_type=_text(body, "content_type"),
            sha256=_text(body, "sha256"),
            related=_text(body, "related", required=False),
        )
        return JsonResponse(
            {
                "file": file_json(upload.file),
                "upload": {"url": upload.url, "method": upload.method, "headers": upload.headers},
            },
            status=201,
            json_dumps_params=_DUMPS,
        )

    @require_POST
    def complete(request: HttpRequest, file_id: str) -> JsonResponse:
        return _json(file_json(service.complete(principal_of(request), file_id)))

    @require_http_methods(["GET", "DELETE"])
    def detail(request: HttpRequest, file_id: str) -> HttpResponse:
        principal = principal_of(request)
        if request.method == "DELETE":
            service.delete_file(principal, file_id)
            return HttpResponse(status=204)
        return _json(file_json(service.get_file(principal, file_id)))

    @require_GET
    def download(request: HttpRequest, file_id: str) -> JsonResponse:
        url = service.download_url(principal_of(request), file_id)
        return _json({"url": url, "expires_in": service.URL_EXPIRES})

    return [
        path("uploads", begin, name="kit-storage-begin"),
        path("files/<str:file_id>/complete", complete, name="kit-storage-complete"),
        path("files/<str:file_id>/download", download, name="kit-storage-download"),
        path("files/<str:file_id>", detail, name="kit-storage-file"),
        path("o/<path:key>", object_view, name="kit-storage-object"),
    ]


def _served() -> ServedByDjango:
    backend = slots.backend.resolve()
    if not isinstance(backend, ServedByDjango):
        raise NotFound("이 저장소는 키트 뷰로 주고받지 않는다")
    return backend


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


@csrf_exempt
@require_http_methods(["GET", "PUT"])
def object_view(request: HttpRequest, key: str) -> HttpResponseBase:
    """서명 주소 끝점 — 서명(메서드·키·만료·형식·길이·이름)만 본다."""
    backend = _served()
    signed = signing.verify(backend.signing_key(), backend.account.id, key, request.GET.dict())
    if signed.method != request.method:
        raise signing.BadSignature("서명 주소가 맞지 않거나 만료됐다")
    if request.method == "PUT":
        if request.content_type != signed.content_type or _length(request) != signed.length:
            raise signing.BadSignature("형식·길이가 서명과 다르다")
        backend.put(key, _read_body(request, signed.length), signed.content_type)
        return HttpResponse(status=200)
    try:
        chunks = backend.open(key)
    except ObjectMissing:
        raise NotFound("객체가 없다") from None
    response = StreamingHttpResponse(chunks, content_type="application/octet-stream")
    response["Content-Disposition"] = (
        content_disposition_header(True, signed.filename or key.rsplit("/", 1)[-1]) or "attachment"
    )
    response["X-Content-Type-Options"] = "nosniff"
    response["Cache-Control"] = "private, no-store"
    return response


def _length(request: HttpRequest) -> int:
    try:
        return int(request.headers.get("Content-Length", ""))
    except ValueError:
        return -1
