"""데모 시나리오 — ASGI 로 서비스하는 학원 앱이 코루틴 MCP 도구를 `async_endpoint` 로 낸다.

처리기·미리보기가 `async def` 이고 ORM 은 `sync_to_async` 로 부른다. 인증·스코프·테넌트 격리·
2단계 확인·감사는 동기 엔드포인트와 같다(같은 규칙을 같은 응답으로).
"""

import asyncio
import json
from typing import Any

import pytest
from asgiref.sync import async_to_sync, sync_to_async
from booking import services
from booking.models import Booking, Course, Student
from django.test import AsyncClient
from pydantic import BaseModel

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.auth.testing import install_test_keys
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.mcp.registry import TOOLS, Tool, ToolContext
from tests.mcp_helpers import kit_token, rpc
from tests.oauth import oauth_client
from tests.people import member

pytestmark = pytest.mark.django_db

MCP = "https://api.academy.test/mcp"


class _Args(BaseModel):
    id: int


def _student_of(ctx: ToolContext, booking_id: int) -> str:
    return services.get_booking(ctx.principal, booking_id).student.name


async def _summary(ctx: ToolContext, args: _Args) -> dict[str, object]:
    await asyncio.sleep(0)  # 외부 호출 자리 — 실제 앱은 여기서 비동기 클라이언트를 기다린다
    student = await sync_to_async(_student_of)(ctx, args.id)
    return {"id": args.id, "student": student}


async def _preview(ctx: ToolContext, args: _Args) -> dict[str, object]:
    return {"will_read": args.id}


SUMMARY = Tool(
    name="booking_summary",
    description="예약 요약(코루틴)",
    scope="booking.read",
    args=_Args,
    handler=_summary,
    read_only=True,
)
SUMMARY_CONFIRM = Tool(
    name="booking_summary_confirmed",
    description="확인 뒤 예약 요약(코루틴 미리보기)",
    scope="booking.read",
    args=_Args,
    handler=_summary,
    confirm=True,
    preview=_preview,
)


def test_coroutine_tools_over_the_async_endpoint() -> None:
    install_test_keys()
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛 수학학원")
    dasom = Tenant.objects.create(slug="dasom", name="다솜 영어학원")
    director = member(hanbit, "director", "owner")
    with with_tenant(hanbit):
        mine = Booking.objects.create(
            course=Course.objects.create(name="수학 1반", instructor=director),
            student=Student.objects.create(name="한빛 학생", phone="010-0000-0001"),
        )
    with with_tenant(dasom):
        theirs = Booking.objects.create(
            course=Course.objects.create(name="영어 1반"),
            student=Student.objects.create(name="다솜 학생", phone="010-0000-0002"),
        )
    app = oauth_client("claude", scopes=("booking.read",))
    token = kit_token(director.user, app, hanbit, scope="booking.read", resource=MCP)

    headers = {"Authorization": f"Bearer {token}", "X-Tenant": "hanbit"}

    async def post_async(message: dict[str, Any]) -> dict[str, Any]:  # Any: JSON 응답
        response = await AsyncClient().post(
            "/mcp/async", json.dumps(message), content_type="application/json", headers=headers
        )
        body: dict[str, Any] = response.json()
        return body

    async def call(name: str, **arguments: object) -> dict[str, Any]:
        return await post_async(rpc("tools/call", {"name": name, "arguments": arguments}))

    async def scenario() -> list[dict[str, Any]]:
        asked = await call("booking_summary_confirmed", id=mine.pk)
        token_value = asked["result"]["structuredContent"]["confirm_token"]
        return [
            await call("booking_summary", id=mine.pk),
            asked,
            await call("booking_summary_confirmed", id=mine.pk, confirm_token=token_value),
            await call("booking_summary", id=theirs.pk),  # 다른 학원 예약
        ]

    with TOOLS.override({SUMMARY.name: SUMMARY, SUMMARY_CONFIRM.name: SUMMARY_CONFIRM}):
        plain, asked, done, foreign = async_to_sync(scenario)()
        listed = async_to_sync(post_async)(rpc("tools/list"))["result"]["tools"]

    assert plain["result"]["structuredContent"] == {"id": mine.pk, "student": "한빛 학생"}
    assert asked["result"]["structuredContent"]["preview"] == {"will_read": mine.pk}
    assert done["result"]["structuredContent"]["student"] == "한빛 학생"
    assert foreign["result"]["isError"] is True  # 테넌트 격리 — 다른 학원 예약은 없는 것
    assert "다솜 학생" not in str(foreign)
    assert "booking_summary" in {t["name"] for t in listed}
    outcomes = [e.meta["outcome"] for e in AuditEvent.objects.filter(action="mcp.tool.called")]
    assert sorted(outcomes) == ["confirm_issued", "ok", "ok", "tool_error"]  # 호출마다 감사 한 줄
