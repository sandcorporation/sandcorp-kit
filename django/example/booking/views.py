"""데모 HTTP — 예약 목록·내보내기·한 건 보기·고치기·수업 바꾸기.

오류는 `KitError` 를 올려 미들웨어가 오류 형식으로 답한다.
"""

import json

from django.http import (
    FileResponse,
    HttpRequest,
    HttpResponse,
    JsonResponse,
    StreamingHttpResponse,
)
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from booking import attachments, documents, inquiries, services
from booking.lists import BOOKINGS, STUDENTS
from booking.models import (
    READ_BOOKING,
    READ_STUDENT,
    UPDATE_STUDENT,
    Booking,
    Course,
    Student,
    StudentAttachment,
)
from booking.sheets import BOOKING_SHEET, STUDENT_SHEET
from sandcorp_kit.ai.http import proposal_json
from sandcorp_kit.core.errors import InvalidArgs, NotFound
from sandcorp_kit.core.fields import pii_policy
from sandcorp_kit.core.listing import list_response
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.documents.http import document_json
from sandcorp_kit.documents.sign_http import request_json
from sandcorp_kit.perm.check import current_principal, require_scope
from sandcorp_kit.privacy.reveal import reveal
from sandcorp_kit.sheets.export import export_response, template_response


@require_GET
@require_scope(READ_BOOKING)
def booking_list(request: HttpRequest) -> JsonResponse:
    return list_response(BOOKINGS, request, current_principal(request))


@require_GET
@require_scope(READ_STUDENT)
def student_list(request: HttpRequest) -> JsonResponse:
    """수강생 목록 — 예약 목록과 같은 규약(`q`·`filter[…]`·`sort`·`page`). 이름·연락처는 마스킹."""
    return list_response(STUDENTS, request, current_principal(request))


@require_GET
@require_scope(READ_BOOKING)
def booking_export(request: HttpRequest) -> FileResponse | StreamingHttpResponse:
    """목록과 같은 쿼리(`q`·`filter[…]`·`sort`) + `format=xlsx|csv`·`encoding=utf-8|cp949`."""
    return export_response(BOOKING_SHEET, request, current_principal(request))


@require_GET
@require_scope(READ_BOOKING)
def booking_template(request: HttpRequest) -> FileResponse:
    return template_response(BOOKING_SHEET)


@require_GET
@require_scope(UPDATE_STUDENT)
def student_export(request: HttpRequest) -> FileResponse | StreamingHttpResponse:
    """수강생 목록 — 일괄 등록 양식과 같은 열(그대로 다시 올리면 변경 0)."""
    return export_response(STUDENT_SHEET, request, current_principal(request))


@require_GET
@require_scope(UPDATE_STUDENT)
def student_template(request: HttpRequest) -> FileResponse:
    return template_response(STUDENT_SHEET)


@require_GET
@require_scope(UPDATE_STUDENT)
def student_detail(request: HttpRequest, student_id: int) -> JsonResponse:
    """수강생 한 명 — 이름·연락처는 마스킹. `?reveal=name,phone&reason=…` 는 `privacy.reveal` 이
    있는 사람에게만 원문(열람마다 접속기록)."""
    principal = current_principal(request)
    student = Student.objects.filter(pk=student_id).first()
    if student is None:
        raise NotFound("없다")
    shown: dict[str, object] = {"id": student.pk}
    wanted = [n for n in request.GET.get("reveal", "").split(",") if n]
    if wanted:
        shown.update(reveal(principal, student, wanted, reason=request.GET.get("reason", "")))
    else:
        policy = pii_policy()
        masked: list[str] = []
        for name in ("name", "phone", "email", "guardian_phone"):
            if not STUDENT_SHEET.list_spec.readable(name, principal.scopes):
                continue
            value = getattr(student, name)
            if not value:
                continue
            shown[name] = (
                policy.mask(student.kit_fields[name].pii or "name", str(value)) if policy else value
            )
            masked.append(name)
        if policy is not None and masked:  # 마스킹한 상세도 목록(`present`)처럼 조회 한 줄
            policy.on_read(principal, Student, masked, 1)
    return JsonResponse(shown, json_dumps_params={"ensure_ascii": False})


def _booking_json(booking: Booking, principal: Principal) -> JsonResponse:
    """한 건도 목록과 같은 필드 공개 규칙으로 낸다."""
    scopes = principal.scopes
    item: dict[str, object] = {"id": booking.pk, "status": booking.status, "memo": booking.memo}
    item["course"] = booking.course_id
    item["student"] = booking.student_id
    item["student__name"] = booking.student.name
    if BOOKINGS.readable("student__phone", scopes):
        item["student__phone"] = booking.student.phone
    # 목록과 같은 마스킹(원문은 `student_detail` 의 `reveal` 로만).
    policy = pii_policy()
    if policy is not None:
        kinds = BOOKINGS.pii_paths(k for k in item if k.startswith("student__"))
        for path, kind in kinds.items():
            item[path] = policy.mask(kind, item[path])
        if kinds:  # 목록(`present`)처럼 조회 한 줄
            policy.on_read(principal, Booking, list(kinds), 1)
    return JsonResponse(item, json_dumps_params={"ensure_ascii": False})


@require_http_methods(["GET", "PATCH"])
def booking_detail(request: HttpRequest, booking_id: int) -> JsonResponse:
    principal = current_principal(request)
    try:
        if request.method == "PATCH":
            memo, status = _patch_args(request)
            booking = services.update_booking(principal, booking_id, memo=memo, status=status)
        else:
            booking = services.get_booking(principal, booking_id)
    except Booking.DoesNotExist as error:
        raise NotFound("예약이 없다") from error
    return _booking_json(booking, principal)


def _patch_args(request: HttpRequest) -> tuple[str | None, str | None]:
    """`{"memo"?: str, "status"?: str}` — 다른 키·틀린 값은 `invalid_args`."""
    try:
        body = json.loads(request.body)
    except ValueError as error:
        raise InvalidArgs("JSON 본문이 필요하다") from error
    if not isinstance(body, dict):
        raise InvalidArgs("JSON 객체가 필요하다")
    fields: dict[str, list[str]] = {k: ["not_allowed"] for k in body.keys() - {"memo", "status"}}
    memo, status = body.get("memo"), body.get("status")
    if memo is not None and (not isinstance(memo, str) or len(memo) > 200):
        fields["memo"] = ["invalid"]
    if status is not None and status not in Booking.Status.values:
        fields["status"] = ["invalid_choice"]
    if fields:
        raise InvalidArgs("고칠 수 없는 값이다", fields=fields)
    return memo, status


@require_POST
def booking_change_course(request: HttpRequest, booking_id: int) -> JsonResponse:
    principal = current_principal(request)
    try:
        course_id = int(json.loads(request.body)["course_id"])
    except (ValueError, KeyError, TypeError) as error:
        raise InvalidArgs("course_id 가 필요하다", fields={"course_id": ["required"]}) from error
    try:
        booking = services.change_course(principal, booking_id, course_id)
    except (Booking.DoesNotExist, Course.DoesNotExist) as error:
        raise NotFound("예약 또는 수업이 없다") from error
    return _booking_json(booking, principal)


@require_POST
def inquiry_draft(request: HttpRequest, inquiry_id: int) -> JsonResponse:
    """AI 답장 초안을 승인 큐에 올린다 → 201 제안. 승인은 다른 직원이 `/kit/ai/proposals/…`."""
    proposal = inquiries.draft_reply(current_principal(request), inquiry_id)
    return JsonResponse(
        proposal_json(proposal), status=201, json_dumps_params={"ensure_ascii": False}
    )


def _attachment_json(attachment: StudentAttachment) -> dict[str, object]:
    file = attachment.file
    return {
        "id": attachment.pk,
        "student": attachment.student_id,
        "file": file.pk,
        "name": file.name,
        "size": file.size,
        "content_type": file.content_type,
        "created_at": attachment.created_at.isoformat(),
    }


def _file_id(request: HttpRequest) -> str:
    try:
        body = json.loads(request.body)
    except ValueError as error:
        raise InvalidArgs("JSON 본문이 필요하다") from error
    file_id = body.get("file") if isinstance(body, dict) else None
    if not isinstance(file_id, str) or not file_id:
        raise InvalidArgs("file 이 필요하다", fields={"file": ["required"]})
    return file_id


@require_http_methods(["GET", "POST"])
def student_attachments(request: HttpRequest, student_id: int) -> JsonResponse:
    """수강생 첨부 — GET 목록, POST `{"file": <ready 파일 id>}` 로 붙이기(201)."""
    principal = current_principal(request)
    try:
        if request.method == "POST":
            created = attachments.attach_file(principal, student_id, _file_id(request))
            return JsonResponse(
                _attachment_json(created), status=201, json_dumps_params={"ensure_ascii": False}
            )
        items = [_attachment_json(a) for a in attachments.list_attachments(principal, student_id)]
    except Student.DoesNotExist as error:
        raise NotFound("수강생이 없다") from error
    return JsonResponse({"items": items}, json_dumps_params={"ensure_ascii": False})


@require_http_methods(["GET", "DELETE"])
def student_attachment(
    request: HttpRequest, student_id: int, attachment_id: int
) -> JsonResponse | HttpResponse:
    """GET 은 서명된 내려받기 주소, DELETE 는 연결과 파일을 함께 지운다(204)."""
    principal = current_principal(request)
    try:
        if request.method == "DELETE":
            attachments.remove(principal, student_id, attachment_id)
            return HttpResponse(status=204)
        url = attachments.download_url(principal, student_id, attachment_id)
    except (Student.DoesNotExist, StudentAttachment.DoesNotExist) as error:
        raise NotFound("첨부가 없다") from error
    return JsonResponse({"url": url}, json_dumps_params={"ensure_ascii": False})


@require_POST
def booking_quote(request: HttpRequest, booking_id: int) -> JsonResponse:
    """예약의 수강료 견적서 PDF 를 발행한다(예약마다 한 장 — 되풀이하면 같은 문서)."""
    doc = documents.issue_quote(current_principal(request), booking_id)
    return JsonResponse(document_json(doc), status=201)


@require_POST
def booking_contract(request: HttpRequest, booking_id: int) -> JsonResponse:
    """예약의 수강 계약서를 발행하고 수강생에게 서명을 요청한다(링크는 수강생에게만 간다)."""
    doc, req = documents.request_contract(current_principal(request), booking_id)
    body = {"document": document_json(doc), "sign_request": request_json(req)}
    return JsonResponse(body, status=201, json_dumps_params={"ensure_ascii": False})


@require_POST
def settlement_document(request: HttpRequest, period_id: str) -> JsonResponse:
    """마감한 정산 기간의 정산서 PDF 를 발행한다."""
    doc = documents.issue_settlement(current_principal(request), period_id)
    return JsonResponse(document_json(doc), status=201)
