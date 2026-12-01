"""데모 서비스 함수. 첫 인자는 `Principal`, 테넌트 행은 `get_scoped` 로만 찾는다."""

from booking.models import Booking, Course
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.core.scoped import get_scoped


def get_booking(principal: Principal, booking_id: int) -> Booking:
    return get_scoped(Booking, booking_id)


def change_course(principal: Principal, booking_id: int, course_id: int) -> Booking:
    """예약을 다른 수업으로 옮긴다. 다른 학원의 수업이면 `Course.DoesNotExist`."""
    booking = get_scoped(Booking, booking_id)
    booking.course = get_scoped(Course, course_id)
    booking.save(update_fields=["course"])
    return booking
