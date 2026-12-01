"""데모 MCP 도구 — 예약 모델 도구 묶음(spec/modules/mcp.md 「데모」).

`list_bookings`·`get_booking`(읽기), `update_booking`(메모·시간만, 2단계 확인).
상태·수업·금액은 MCP 로 바꾸지 않는다 — 허용 목록 밖이라 `invalid_args`.
목록은 HTTP 와 같은 정의(`booking.lists.BOOKINGS`)라 필드 공개·검색 규칙이 같다.
"""

from booking import services
from booking.lists import BOOKINGS
from booking.models import READ_BOOKING, UPDATE_BOOKING, Booking
from sandcorp_kit.mcp.toolset import ModelToolset

BOOKING_TOOLS = ModelToolset(
    Booking,
    BOOKINGS,
    scopes={"read": READ_BOOKING, "write": UPDATE_BOOKING},
    write_fields=["memo", "starts_at"],
    service=services,
    confirm=["update"],
)
BOOKING_TOOLS.register()
