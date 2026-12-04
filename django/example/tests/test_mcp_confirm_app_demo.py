"""데모 시나리오 — 학원 앱이 자기 확인 번호 체계를 두고 MCP 도구를 `confirm="app"` 으로 연다.

앱이 발급한 번호(5분·한 번만)를 `confirm_token` 인자로 받아 처리기가 확인한다. 키트는 발급·소비·
미리보기를 하지 않고(`confirm_issued` 감사·`UsedConfirmToken` 없음), 번호는 감사에 남지 않는다.
"""

import json
from collections.abc import Iterator
from typing import Any

import pytest
from booking import app_confirm, services
from booking.models import Booking, Course, Student
from django.core.cache import cache
from django.test import Client
from pydantic import BaseModel

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.auth.testing import install_test_keys
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.mcp.models import UsedConfirmToken
from sandcorp_kit.mcp.registry import TOOLS, Tool, ToolContext
from tests.mcp_helpers import kit_token, post, rpc
from tests.oauth import oauth_client
from tests.people import member

pytestmark = pytest.mark.django_db

MCP = "https://api.academy.test/mcp"


class _Args(BaseModel):
    id: int


def _confirm_booking(ctx: ToolContext, args: _Args) -> dict[str, object]:
    app_confirm.redeem(ctx.confirm_token, ctx.principal.user_id, args.id)
    booking = services.update_booking(ctx.principal, args.id, memo=None, status="confirmed")
    return {"id": booking.pk, "status": booking.status}


CONFIRM_BOOKING = Tool(
    name="confirm_booking",
    description="예약을 확정한다. 학원 앱이 발급한 확인 번호가 필요하다.",
    scope="booking.update",
    args=_Args,
    handler=_confirm_booking,
    confirm="app",
    confirm_description="학원 앱이 발급한 확인 번호(5분, 한 번만)",
)


@pytest.fixture(autouse=True)
def _tool() -> Iterator[None]:
    cache.clear()
    with TOOLS.override({CONFIRM_BOOKING.name: CONFIRM_BOOKING}):
        yield


def test_app_issued_code_confirms_a_booking_once() -> None:
    install_test_keys()
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛 수학학원")
    director = member(hanbit, "director", "owner")
    with with_tenant(hanbit):
        booking = Booking.objects.create(
            course=Course.objects.create(name="수학 1반", instructor=director),
            student=Student.objects.create(name="가상 학생", phone="010-0000-0001"),
        )
    app = oauth_client("claude", scopes=("booking.update", "booking.confirm"))
    token = kit_token(
        director.user, app, hanbit, scope="booking.update booking.confirm", resource=MCP
    )
    claude = Client(headers={"X-Tenant": "hanbit"})

    def call(**arguments: object) -> dict[str, Any]:  # Any: JSON 응답
        message = rpc("tools/call", {"name": "confirm_booking", "arguments": arguments})
        result: dict[str, Any] = post(claude, message, token=token).json()["result"]
        return result

    listed = post(claude, rpc("tools/list"), token=token).json()["result"]["tools"]
    schema = next(t for t in listed if t["name"] == "confirm_booking")["inputSchema"]
    assert schema["properties"]["confirm_token"]["description"].startswith("학원 앱이 발급한")

    assert call(id=booking.pk)["structuredContent"]["error"] == "confirm_required"  # 번호 없음
    code = app_confirm.issue(str(director.user_id), booking.pk)
    done = call(id=booking.pk, confirm_token=code)
    assert done["structuredContent"] == {"id": booking.pk, "status": "confirmed"}
    again = call(id=booking.pk, confirm_token=code)  # 앱의 재사용 방지
    assert again["structuredContent"]["error"] == "invalid_confirm_code"
    forged = call(id=booking.pk, confirm_token="가짜-번호")
    assert forged["structuredContent"]["error"] == "invalid_confirm_code"

    assert not UsedConfirmToken.objects.exists()  # 키트 확인 엔진은 쓰지 않았다
    rows = list(AuditEvent.objects.filter(action="mcp.tool.called"))
    assert {r.meta["outcome"] for r in rows} <= {"ok", "denied", "tool_error"}
    assert code not in json.dumps([r.meta for r in rows], ensure_ascii=False)  # 번호는 감사에 없다
