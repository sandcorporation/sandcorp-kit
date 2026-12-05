"""가져오기 HTTP(spec/openapi/sheets.yaml, `ninja` extra).

`api.add_router("kit/sheets/", router(<요청 → 주체>))`.

| 길 | 뜻 |
|---|---|
| `POST specs/<key>/imports` | 올리기(multipart `file`) → 201 작업(미리보기) |
| `GET imports/<id>` | 작업 |
| `POST imports/<id>/commit` | 확정 `{"mode": "all_or_nothing"(기본)·"valid_only"}` |
| `GET imports/<id>/errors.xlsx` | 오류 파일(올린 사람, 또는 `sheets.import`+대상 쓰기 권한) |

작업 JSON·오류 파일은 보는 사람의 필드 공개(`visible_columns`)를 따른다(`importing.job_errors`).
앱이 직접 쓰는 내보내기·양식(`sheets.export`)은 이 Router 밖이다.
"""

from __future__ import annotations

from typing import Annotated, Any

from django.http import HttpRequest, HttpResponse
from django.utils.http import content_disposition_header
from ninja import Router
from ninja.files import UploadedFile
from ninja.params import functions as param_functions
from ninja.responses import Status
from pydantic import AfterValidator, BeforeValidator, WithJsonSchema

from sandcorp_kit.core.api import (
    TENANT_HEADER,
    KitIn,
    KitOut,
    PrincipalOf,
    errors,
    field_error,
    headers,
    kit_router,
    seal,
)
from sandcorp_kit.core.errors import NotFound
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.sheets import importing
from sandcorp_kit.sheets.export import XLSX
from sandcorp_kit.sheets.models import ImportJob
from sandcorp_kit.sheets.reader import MAX_BYTES, FileTooLarge
from sandcorp_kit.sheets.spec import SheetSpec, registered


def _present(value: object) -> object:
    if value is None:
        raise field_error("required", "file 이 필요하다")
    return value


def _mode(value: object) -> object:
    if value not in importing.COMMIT_MODES:
        raise field_error("invalid_choice", "mode 가 틀렸다")
    return value


def _as_mode_object(value: object) -> object:
    """객체가 아닌 본문은 조용히 기본 mode 가 되지 않고 `mode` 의 `invalid_choice` 다."""
    return value if isinstance(value, dict) else {"mode": None}


_Sent = Annotated[UploadedFile, BeforeValidator(_present)]
_Mode = Annotated[
    Any,
    AfterValidator(_mode),
    WithJsonSchema(
        {"type": "string", "enum": list(importing.COMMIT_MODES), "default": "all_or_nothing"}
    ),
]


class KitSheetsCommitIn(KitIn):
    mode: _Mode = "all_or_nothing"


_CommitBody = Annotated[KitSheetsCommitIn, BeforeValidator(_as_mode_object)]


class KitSheetsRowError(KitOut):
    row: int
    column: str
    code: str
    message: str
    value: str


class KitSheetsJob(KitOut):
    id: str
    spec: str
    file_name: str
    status: Annotated[
        str, WithJsonSchema({"type": "string", "enum": list(ImportJob.Status.values)})
    ]
    total: int
    valid: int
    invalid: int
    errors: list[KitSheetsRowError]
    commit_mode: Annotated[
        str | None,
        WithJsonSchema({"type": ["string", "null"], "enum": [*importing.COMMIT_MODES, None]}),
    ]
    created_at: Annotated[str, WithJsonSchema({"type": "string", "format": "date-time"})]
    committed_at: Annotated[
        str | None, WithJsonSchema({"type": ["string", "null"], "format": "date-time"})
    ]


def job_json(principal: Principal, job: ImportJob) -> dict[str, object]:
    return {
        "id": job.pk,
        "spec": job.spec_key,
        "file_name": job.file_name,
        "status": job.status,
        "total": job.total,
        "valid": job.valid,
        "invalid": job.invalid,
        "errors": importing.job_errors(principal, _spec(job.spec_key), job),
        "commit_mode": job.commit_mode or None,
        "created_at": job.created_at.isoformat(),
        "committed_at": None if job.committed_at is None else job.committed_at.isoformat(),
    }


def _spec(key: str) -> SheetSpec:
    spec = registered(key)
    if spec is None:
        raise NotFound("가져오기 시트가 없다")
    return spec


def router(principal_of: PrincipalOf) -> Router:
    routes = kit_router("kit-sheets")
    tenant = headers(TENANT_HEADER)

    def who(request: HttpRequest) -> Principal:
        return request.auth  # type: ignore[attr-defined, no-any-return]  # `auth` 결과

    def uploader(request: HttpRequest) -> Principal:
        """파일 검사보다 먼저 — 없는 시트는 404, 그다음 로그인."""
        match = request.resolver_match
        _spec("" if match is None else str(match.kwargs["key"]))
        return principal_of(request)

    @routes.post(
        "specs/{key}/imports",
        auth=uploader,
        throttle=[],
        response={201: KitSheetsJob, **errors(400, 401, 403, 404, 413)},
        operation_id="uploadImport",
        url_name="kit-sheets-upload",
        summary="파일 올리기 → 미리보기(validated)",
        openapi_extra={
            **tenant,
            "requestBody": {"content": {"multipart/form-data": {"schema": {"required": ["file"]}}}},
        },
    )
    def upload(
        request: HttpRequest,
        key: str,
        file: _Sent = param_functions.File(None, validate_default=True),
    ) -> Status[dict[str, object]]:
        principal = who(request)
        if file.size is not None and file.size > MAX_BYTES:
            raise FileTooLarge("파일은 10MB 까지")  # 읽기 전에 거부
        job = importing.upload(principal, _spec(key), file.name or "", file.read(MAX_BYTES + 1))
        return Status(201, job_json(principal, job))

    @routes.get(
        "imports/{job_id}",
        auth=principal_of,
        throttle=[],
        response={200: KitSheetsJob, **errors(401, 403, 404)},
        operation_id="getImport",
        url_name="kit-sheets-import",
        summary="작업",
        openapi_extra=tenant,
    )
    def detail(request: HttpRequest, job_id: str) -> dict[str, object]:
        principal = who(request)
        return job_json(principal, importing.get_job(principal, job_id))

    @routes.post(
        "imports/{job_id}/commit",
        auth=principal_of,
        throttle=[],
        response={200: KitSheetsJob, **errors(400, 401, 403, 404, 409)},
        operation_id="commitImport",
        url_name="kit-sheets-commit",
        summary="확정(다시 검증하고 저장)",
        openapi_extra=tenant,
    )
    def commit(
        request: HttpRequest,
        job_id: str,
        payload: _CommitBody = param_functions.Body({}, validate_default=True),
    ) -> dict[str, object]:
        principal = who(request)
        job = importing.get_job(principal, job_id)
        done = importing.commit(principal, _spec(job.spec_key), job_id, payload.mode)
        return job_json(principal, done)

    @routes.get(
        "imports/{job_id}/errors.xlsx",
        auth=principal_of,
        throttle=[],
        response={200: None, **errors(401, 403, 404)},
        operation_id="downloadImportErrors",
        url_name="kit-sheets-errors",
        summary="오류 파일(원본 + 「오류」 열)",
        openapi_extra={
            **tenant,
            "responses": {200: {"content": {XLSX: {"schema": {"type": "string"}}}}},
        },
    )
    def error_file(request: HttpRequest, job_id: str) -> HttpResponse:
        principal = who(request)
        job = importing.get_job(principal, job_id)
        content = importing.error_file(principal, _spec(job.spec_key), job_id)
        response = HttpResponse(content, content_type=XLSX)
        response["Content-Disposition"] = content_disposition_header(
            as_attachment=True, filename=f"{job.spec_key}-errors-{job.pk}.xlsx"
        )
        return response

    return seal(routes)
