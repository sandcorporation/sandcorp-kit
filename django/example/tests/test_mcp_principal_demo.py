"""데모 시나리오 — 학원 직원이 웹 로그인(세션)만으로 MCP 를 부른다(`MCP["PRINCIPAL_RESOLVER"]`).

OAuth 토큰·`BearerMiddleware` 없이 앱의 세션 인증이 주체를 정한다. 테넌트 격리·스코프 규칙·감사의
행위자는 그대로다.
"""

import copy
from typing import Any, cast

import pytest
from booking.models import Booking, Course, Student
from django.conf import settings
from django.test import Client, override_settings

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Tenant
from tests.mcp_helpers import post, rpc
from tests.people import member

pytestmark = pytest.mark.django_db


def _enabled() -> Any:  # Any: override_settings 문맥
    kit = copy.deepcopy(settings.SANDCORP_KIT)
    cast(dict[str, object], kit["MCP"])["PRINCIPAL_RESOLVER"] = "booking.mcp_principal.resolve"
    middleware = [m for m in settings.MIDDLEWARE if "BearerMiddleware" not in m]
    return override_settings(SANDCORP_KIT=kit, MIDDLEWARE=middleware)


def _seed(tenant: Tenant, student: str) -> None:
    with with_tenant(tenant):
        Booking.objects.create(
            course=Course.objects.create(name="수학 1반"),
            student=Student.objects.create(name=student, phone="010-0000-0000"),
        )


def test_staff_session_calls_mcp_without_oauth_token() -> None:
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛 수학학원")
    dasom = Tenant.objects.create(slug="dasom", name="다솜 영어학원")
    director = member(hanbit, "director", "owner")
    _seed(hanbit, "한빛 학생")
    _seed(dasom, "다솜 학생")
    staff = Client(headers={"X-Tenant": "hanbit"})
    staff.force_login(director.user)
    call = rpc("tools/call", {"name": "list_bookings", "arguments": {}})
    with _enabled():
        listed = post(staff, rpc("tools/list"), token=None).json()["result"]["tools"]
        assert "list_bookings" in {t["name"] for t in listed}
        result = post(staff, call, token=None).json()["result"]
        names = [item["student__name"] for item in result["structuredContent"]["items"]]
        assert names == [
            "한***생"
        ]  # 테넌트 격리 — 다솜 학생은 안 보인다. 이름은 마스킹(원문 열람 스코프 없음)
        event = AuditEvent.objects.get(action="mcp.tool.called")
        assert (event.via, event.actor_sub) == ("mcp", str(director.user_id))
        # 다른 테넌트로 바꿔 부르면 멤버십이 없어 거부된다
        staff.defaults["HTTP_X_TENANT"] = "dasom"
        assert post(staff, call, token=None).status_code == 403


def test_logged_out_browser_gets_the_resolvers_401() -> None:
    Tenant.objects.create(slug="hanbit", name="한빛 수학학원")
    anonymous = Client(headers={"X-Tenant": "hanbit"})
    with _enabled():
        response = post(anonymous, rpc("ping"), token=None)
    assert response.status_code == 401 and response.json()["error"] == "unauthenticated"
