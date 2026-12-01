"""시험 모듈 — 데모의 `reply_inquiry` 를 다른 처리 함수로 또 등록한다(앱 적재 때 겹침 흉내)."""

from pydantic import BaseModel

from sandcorp_kit.mcp.registry import ToolContext, tool


class NoArgs(BaseModel):
    pass


@tool(name="reply_inquiry", scope="booking.read", args=NoArgs, read_only=True)
def other_reply(ctx: ToolContext, args: NoArgs) -> None:
    return None
