"""데모 MCP 도구 — 예약 목록(spec/modules/mcp.md 「데모」).

HTTP 목록과 같은 목록 정의(`booking.lists.BOOKINGS`)를 써서 필드 공개·검색 규칙이 같다.
"""

from typing import Literal

from pydantic import BaseModel, Field

from booking.lists import BOOKINGS
from booking.models import READ_BOOKING
from sandcorp_kit.mcp.registry import ToolContext, tool


class ListBookingsArgs(BaseModel):
    q: str = Field("", max_length=100, description="학생 이름·전화·수업 이름·메모 검색어")
    status: Literal["", "requested", "confirmed", "cancelled"] = Field("", description="예약 상태")
    page: int = Field(1, ge=1)
    page_size: int = Field(20, ge=1, le=50)


@tool(name="list_bookings", scope=READ_BOOKING, args=ListBookingsArgs, read_only=True)
def list_bookings(ctx: ToolContext, args: ListBookingsArgs) -> dict[str, object]:
    """학원 예약 목록을 검색한다."""
    query = {"page": str(args.page), "page_size": str(args.page_size)}
    if args.q:
        query["q"] = args.q
    if args.status:
        query["filter[status]"] = args.status
    return dict(BOOKINGS.run(ctx.principal, query))
