"""데모 객체 규칙 — 담당 강사만 자기 수업의 예약을 고친다(spec/modules/perm.md 「데모」)."""

from django.db import models

from booking.models import UPDATE_ANY_BOOKING, UPDATE_BOOKING, Booking
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.core.scopes import has_scope
from sandcorp_kit.perm.rules import rule


@rule(UPDATE_BOOKING, Booking)
class OwnCourseOnly:
    @staticmethod
    def test(principal: Principal, booking: Booking) -> bool:
        if has_scope(principal.scopes, UPDATE_ANY_BOOKING):
            return True
        instructor = booking.course.instructor_id
        return instructor is not None and instructor == principal.membership_id

    @staticmethod
    def filter(principal: Principal, qs: models.QuerySet[Booking]) -> models.QuerySet[Booking]:
        if has_scope(principal.scopes, UPDATE_ANY_BOOKING):
            return qs
        if principal.membership_id is None:
            return qs.none()
        return qs.filter(course__instructor_id=principal.membership_id)
