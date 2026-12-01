"""데모 HTTP — 예약 목록·한 건 보기·수업 바꾸기.

오류는 `KitError` 를 올려 미들웨어가 오류 형식으로 답한다.
"""

import json

from django.http import HttpRequest, JsonResponse
from django.views.decorators.http import require_GET, require_POST

from booking import services
from booking.access import demo_principal
from booking.lists import BOOKINGS
from booking.models import Booking, Course
from sandcorp_kit.core.errors import InvalidArgs, NotFound
from sandcorp_kit.core.listing import list_response


@require_GET
def booking_list(request: HttpRequest) -> JsonResponse:
    return list_response(BOOKINGS, request, demo_principal(request))


def _booking_json(booking: Booking, scopes: frozenset[str]) -> JsonResponse:
    """한 건도 목록과 같은 필드 공개 규칙으로 낸다."""
    item: dict[str, object] = {"id": booking.pk, "status": booking.status, "memo": booking.memo}
    item["course"] = booking.course_id
    item["student"] = booking.student_id
    item["student__name"] = booking.student.name
    if BOOKINGS.readable("student__phone", scopes):
        item["student__phone"] = booking.student.phone
    return JsonResponse(item, json_dumps_params={"ensure_ascii": False})


@require_GET
def booking_detail(request: HttpRequest, booking_id: int) -> JsonResponse:
    principal = demo_principal(request)
    try:
        return _booking_json(services.get_booking(principal, booking_id), principal.scopes)
    except Booking.DoesNotExist as error:
        raise NotFound("예약이 없다") from error


@require_POST
def booking_change_course(request: HttpRequest, booking_id: int) -> JsonResponse:
    principal = demo_principal(request)
    try:
        course_id = int(json.loads(request.body)["course_id"])
    except (ValueError, KeyError, TypeError) as error:
        raise InvalidArgs("course_id 가 필요하다", fields={"course_id": ["required"]}) from error
    try:
        booking = services.change_course(principal, booking_id, course_id)
    except (Booking.DoesNotExist, Course.DoesNotExist) as error:
        raise NotFound("예약 또는 수업이 없다") from error
    return _booking_json(booking, principal.scopes)
