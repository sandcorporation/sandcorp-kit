"""데모 HTTP — 예약 한 건 보기·수업 바꾸기. 오류 형식은 `{"error", "message"}`."""

import json

from django.http import HttpRequest, JsonResponse
from django.views.decorators.http import require_GET, require_POST

from booking import services
from booking.models import Booking, Course
from sandcorp_kit.core.tenancy import request_principal


def _error(code: str, message: str, status: int) -> JsonResponse:
    return JsonResponse({"error": code, "message": message}, status=status)


def _booking_json(booking: Booking) -> JsonResponse:
    return JsonResponse(
        {
            "id": booking.pk,
            "course_id": booking.course_id,
            "student_name": booking.student_name,
            "status": booking.status,
        }
    )


@require_GET
def booking_detail(request: HttpRequest, booking_id: int) -> JsonResponse:
    principal = request_principal(request)
    if principal is None:
        return _error("unauthenticated", "로그인이 필요하다", 401)
    try:
        return _booking_json(services.get_booking(principal, booking_id))
    except Booking.DoesNotExist:
        return _error("not_found", "예약이 없다", 404)


@require_POST
def booking_change_course(request: HttpRequest, booking_id: int) -> JsonResponse:
    principal = request_principal(request)
    if principal is None:
        return _error("unauthenticated", "로그인이 필요하다", 401)
    try:
        course_id = int(json.loads(request.body)["course_id"])
    except (ValueError, KeyError, TypeError):
        return _error("invalid_args", "course_id 가 필요하다", 400)
    try:
        booking = services.change_course(principal, booking_id, course_id)
    except (Booking.DoesNotExist, Course.DoesNotExist):
        return _error("not_found", "예약 또는 수업이 없다", 404)
    return _booking_json(booking)
