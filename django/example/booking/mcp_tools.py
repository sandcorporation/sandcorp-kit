"""데모 MCP 도구 — 예약 모델 도구 묶음(spec/modules/mcp.md 「데모」).

`list_bookings`·`get_booking`(읽기), `update_booking`(메모·시간만, 2단계 확인),
`reply_inquiry`·`refund_payment`(사람 승인 필요 — 실행하지 않고 승인 큐에 제안만 만든다).
상태·수업·금액은 MCP 로 바꾸지 않는다 — 허용 목록 밖이라 `invalid_args`.
목록은 HTTP 와 같은 정의(`booking.lists.BOOKINGS`)라 필드 공개·검색 규칙이 같다.
"""

from pydantic import BaseModel, Field

from booking import services
from booking.lists import BOOKINGS
from booking.models import READ_BOOKING, REPLY_INQUIRY, UPDATE_BOOKING, Booking
from booking.payments import REFUND_PAYMENT
from sandcorp_kit.core.errors import Rejected
from sandcorp_kit.mcp.registry import ToolContext, tool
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


class ReplyArgs(BaseModel):
    inquiry: int
    body: str = Field(min_length=1, max_length=2000)


@tool(
    name="reply_inquiry",
    scope=REPLY_INQUIRY,
    args=ReplyArgs,
    approval="human",
    action=REPLY_INQUIRY,
    destructive=True,
    description="수강생 문의에 답장 메일을 보낸다. 학원 직원이 웹에서 승인해야 나간다.",
)
def reply_inquiry(ctx: ToolContext, args: ReplyArgs) -> None:
    raise Rejected("사람 승인 도구는 승인 큐가 실행한다", code="approval_required")


class RefundArgs(BaseModel):
    payment: str = Field(min_length=1, max_length=26)
    amount: int = Field(gt=0)
    reason: str = Field(default="", max_length=200)


@tool(
    name="refund_payment",
    scope=REFUND_PAYMENT,
    args=RefundArgs,
    approval="human",
    action=REFUND_PAYMENT,
    destructive=True,
    description="결제를 환불한다. 학원 직원이 웹에서 승인해야 나간다.",
)
def refund_payment(ctx: ToolContext, args: RefundArgs) -> None:
    raise Rejected("사람 승인 도구는 승인 큐가 실행한다", code="approval_required")
