"""데모 목록 정의. HTTP·MCP(`list_bookings`)·엑셀이 같은 정의를 쓴다."""

from booking.models import Booking, Student
from sandcorp_kit.core.listing import ListSpec

BOOKINGS = ListSpec(
    Booking,
    fields=[
        "status",
        "memo",
        "starts_at",
        "course",
        "course__name",
        "student",
        "student__name",
        "student__phone",
    ],
    search=["student__name", "student__phone", "course__name", "memo"],
    filters={
        "status": ["exact", "in"],
        "course": ["exact", "in"],
        "student": ["exact"],
        "student__name": ["exact"],
        "student__phone": ["exact"],
        "starts_at": ["gte", "lte"],
    },
    sorts=["status", "starts_at", "course__name", "student__name", "student__phone"],
    group_by=["status", "course"],
)

STUDENTS = ListSpec(
    Student,
    fields=["name", "phone", "email", "course", "course__name"],
    search=["name", "phone"],
    filters={"course": ["exact"]},
    sorts=["name", "phone"],
)
