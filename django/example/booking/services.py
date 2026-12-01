"""데모 서비스 함수. 첫 인자는 `Principal`, 테넌트 행은 `get_scoped` 로만 찾는다."""

from collections.abc import Mapping

from django.db import transaction

from booking.models import CONFIRM_BOOKING, READ_BOOKING, UPDATE_BOOKING, Booking, Course
from sandcorp_kit.core.errors import InvalidArgs
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.core.scoped import get_scoped
from sandcorp_kit.perm.check import require


def get_booking(principal: Principal, booking_id: int) -> Booking:
    require(principal, READ_BOOKING)
    return get_scoped(Booking, booking_id)


def change_course(principal: Principal, booking_id: int, course_id: int) -> Booking:
    """예약을 다른 수업으로 옮긴다. 다른 학원의 수업이면 `Course.DoesNotExist`.

    객체 규칙은 옮기기 전과 뒤 둘 다 — 담당 강사는 자기 수업 사이에서만 옮긴다.
    """
    require(principal, UPDATE_BOOKING)
    booking = get_scoped(Booking, booking_id)
    require(principal, UPDATE_BOOKING, booking)
    booking.course = get_scoped(Course, course_id)
    require(principal, UPDATE_BOOKING, booking)
    booking.save(update_fields=["course"])
    return booking


def update_booking(
    principal: Principal, booking_id: int, *, memo: str | None, status: str | None
) -> Booking:
    """메모를 고치고 상태를 바꾼다. 한 트랜잭션 — 상태 바꾸기가 거부되면 메모도 그대로다.

    `booking.update` 와 객체 규칙(담당 강사, 원장은 `booking.update_any`)이 필요하고,
    `confirmed` 로 바꾸려면 `booking.confirm` 도 필요하다.
    거부는 롤백 뒤에도 보안 기록에 남는다(`require`).
    """
    require(principal, UPDATE_BOOKING)
    # 객체 규칙(담당 강사만)은 트랜잭션 밖에서 — 거부 기록이 어느 DB 에서나 남는다.
    require(principal, UPDATE_BOOKING, get_scoped(Booking, booking_id))
    with transaction.atomic():
        booking = get_scoped(Booking, booking_id)
        if memo is not None:
            booking.memo = memo
            booking.save(update_fields=["memo"])
        if status is not None and status != booking.status:
            if status == Booking.Status.CONFIRMED:
                require(principal, CONFIRM_BOOKING, booking)
            booking.status = status
            booking.save(update_fields=["status"])
        return booking


UPDATABLE = frozenset({"memo", "starts_at"})


def update(principal: Principal, booking_id: int, changes: Mapping[str, object]) -> Booking:
    """메모·시간만 고친다(MCP `update_booking`). 상태는 `update_booking`·전용 동작으로만.

    `changes` 의 키만 바꾼다(`starts_at=None` 은 시간 지우기). 권한은 `update_booking` 과 같다.
    """
    if not changes or not changes.keys() <= UPDATABLE:
        raise InvalidArgs("고칠 수 없는 값이다", fields={k: ["not_allowed"] for k in changes})
    require(principal, UPDATE_BOOKING)
    require(principal, UPDATE_BOOKING, get_scoped(Booking, booking_id))
    with transaction.atomic():
        booking = get_scoped(Booking, booking_id)
        for name, value in changes.items():
            setattr(booking, name, value)
        booking.save(update_fields=list(changes))
        return booking
