"""데모 HTTP — 예약 목록·내보내기·한 건 보기·고치기·수업 바꾸기.

오류는 `KitError` 를 올려 미들웨어가 오류 형식으로 답한다.
"""

import json

from django.http import FileResponse, HttpRequest, JsonResponse, StreamingHttpResponse
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from booking import inquiries, services
from booking.lists import BOOKINGS
from booking.models import READ_BOOKING, UPDATE_STUDENT, Booking, Course
from booking.sheets import BOOKING_SHEET, STUDENT_SHEET
from sandcorp_kit.ai.http import proposal_json
from sandcorp_kit.core.errors import InvalidArgs, NotFound
from sandcorp_kit.core.listing import list_response
from sandcorp_kit.perm.check import current_principal, require_scope
from sandcorp_kit.sheets.export import export_response, template_response


@require_GET
@require_scope(READ_BOOKING)
def booking_list(request: HttpRequest) -> JsonResponse:
    return list_response(BOOKINGS, request, current_principal(request))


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


def _booking_json(booking: Booking, scopes: frozenset[str]) -> JsonResponse:
    """한 건도 목록과 같은 필드 공개 규칙으로 낸다."""
    item: dict[str, object] = {"id": booking.pk, "status": booking.status, "memo": booking.memo}
    item["course"] = booking.course_id
    item["student"] = booking.student_id
    item["student__name"] = booking.student.name
    if BOOKINGS.readable("student__phone", scopes):
        item["student__phone"] = booking.student.phone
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
    return _booking_json(booking, principal.scopes)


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
    return _booking_json(booking, principal.scopes)


@require_POST
def inquiry_draft(request: HttpRequest, inquiry_id: int) -> JsonResponse:
    """AI 답장 초안을 승인 큐에 올린다 → 201 제안. 승인은 다른 직원이 `/kit/ai/proposals/…`."""
    proposal = inquiries.draft_reply(current_principal(request), inquiry_id)
    return JsonResponse(
        proposal_json(proposal), status=201, json_dumps_params={"ensure_ascii": False}
    )
