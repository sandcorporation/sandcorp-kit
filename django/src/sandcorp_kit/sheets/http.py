"""가져오기 HTTP — `path("kit/sheets/", include(import_urls(<요청 → 주체>)))`.

| 길 | 뜻 |
|---|---|
| `POST specs/<key>/imports` | 올리기(multipart `file`) → 201 작업(미리보기) |
| `GET imports/<id>` | 작업 |
| `POST imports/<id>/commit` | 확정 `{"mode": "all_or_nothing"(기본)·"valid_only"}` |
| `GET imports/<id>/errors.xlsx` | 오류 파일(올린 사람, 또는 `sheets.import`+대상 쓰기 권한) |

작업 JSON·오류 파일은 보는 사람의 필드 공개(`visible_columns`)를 따른다(`importing.job_errors`).
"""

from __future__ import annotations

import json
from collections.abc import Callable

from django.http import HttpRequest, HttpResponse, JsonResponse
from django.urls import URLPattern, path
from django.utils.http import content_disposition_header
from django.views.decorators.http import require_GET, require_POST

from sandcorp_kit.core.errors import InvalidArgs, NotFound
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.sheets import importing
from sandcorp_kit.sheets.export import XLSX
from sandcorp_kit.sheets.models import ImportJob
from sandcorp_kit.sheets.reader import MAX_BYTES, FileTooLarge
from sandcorp_kit.sheets.spec import SheetSpec, registered

PrincipalOf = Callable[[HttpRequest], Principal]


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


def _answer(principal: Principal, job: ImportJob, status: int = 200) -> JsonResponse:
    return JsonResponse(
        job_json(principal, job), status=status, json_dumps_params={"ensure_ascii": False}
    )


def _spec(key: str) -> SheetSpec:
    spec = registered(key)
    if spec is None:
        raise NotFound("가져오기 시트가 없다")
    return spec


def import_urls(principal_of: PrincipalOf) -> list[URLPattern]:
    @require_POST
    def upload(request: HttpRequest, key: str) -> JsonResponse:
        spec = _spec(key)
        principal = principal_of(request)
        sent = request.FILES.get("file")
        if sent is None:
            raise InvalidArgs("file 이 필요하다", fields={"file": ["required"]})
        if sent.size is not None and sent.size > MAX_BYTES:
            raise FileTooLarge("파일은 10MB 까지")  # 읽기 전에 거부
        job = importing.upload(principal, spec, sent.name or "", sent.read(MAX_BYTES + 1))
        return _answer(principal, job, 201)

    @require_GET
    def detail(request: HttpRequest, job_id: str) -> JsonResponse:
        principal = principal_of(request)
        return _answer(principal, importing.get_job(principal, job_id))

    @require_POST
    def commit(request: HttpRequest, job_id: str) -> JsonResponse:
        principal = principal_of(request)
        try:
            body = json.loads(request.body or b"{}")
        except ValueError as error:
            raise InvalidArgs("JSON 본문이 필요하다") from error
        mode = body.get("mode", "all_or_nothing") if isinstance(body, dict) else None
        if mode not in importing.COMMIT_MODES:
            raise InvalidArgs("mode 가 틀렸다", fields={"mode": ["invalid_choice"]})
        job = importing.get_job(principal, job_id)
        return _answer(principal, importing.commit(principal, _spec(job.spec_key), job_id, mode))

    @require_GET
    def errors(request: HttpRequest, job_id: str) -> HttpResponse:
        principal = principal_of(request)
        job = importing.get_job(principal, job_id)
        content = importing.error_file(principal, _spec(job.spec_key), job_id)
        response = HttpResponse(content, content_type=XLSX)
        response["Content-Disposition"] = content_disposition_header(
            as_attachment=True, filename=f"{job.spec_key}-errors-{job.pk}.xlsx"
        )
        return response

    return [
        path("specs/<str:key>/imports", upload, name="kit-sheets-upload"),
        path("imports/<str:job_id>", detail, name="kit-sheets-import"),
        path("imports/<str:job_id>/commit", commit, name="kit-sheets-commit"),
        path("imports/<str:job_id>/errors.xlsx", errors, name="kit-sheets-errors"),
    ]
