"""데모 목록 정의. HTTP·(뒤 티켓의) MCP·엑셀이 같은 정의를 쓴다."""

from booking.models import Booking
from sandcorp_kit.core.listing import ListSpec

BOOKINGS = ListSpec(
    Booking,
    fields=[
        "status",
        "memo",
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
    },
    sorts=["status", "course__name", "student__name", "student__phone"],
    group_by=["status", "course"],
)
