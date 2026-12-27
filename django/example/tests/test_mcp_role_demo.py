"""데모 시나리오 — Claude 와 대화하던 중에 원장이 강사의 역할을 좁힌다(#394).

강사의 토큰에는 `booking.update` 가 그대로 있다. 다시 로그인하라는 답(403) 대신 권한이 없다는
까닭이 도구 결과로 오고, 역할을 되돌리면 같은 토큰으로 수정이 된다.
"""

from typing import Any

import pytest
from booking.models import Booking, Course, Student
from django.test import Client

from sandcorp_kit.auth.testing import install_test_keys
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.mcp.protocol import ROLE_BLOCKED
from tests.mcp_helpers import MCP_RESOURCE, kit_token, post, rpc
from tests.oauth import oauth_client
from tests.people import login, member

pytestmark = pytest.mark.django_db

HANBIT = {"X-Tenant": "hanbit"}


def test_narrowed_role_gets_the_reason_and_restored_role_updates() -> None:
    install_test_keys()
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛 수학학원")
    director = login(member(hanbit, "director", "admin"))
    teacher = member(hanbit, "teacher", "staff")
    with with_tenant(hanbit):
        booking = Booking.objects.create(
            course=Course.objects.create(name="수학 1반", instructor=teacher),
            student=Student.objects.create(name="가상 학생 김", phone="010-0000-1234"),
        )
    app = oauth_client("claude", scopes=("booking.read", "booking.update"))
    token = kit_token(
        teacher.user, app, hanbit, scope="booking.read booking.update", resource=MCP_RESOURCE
    )
    claude = Client(headers=HANBIT)
    change: dict[str, object] = {"id": booking.pk, "memo": "보강 확정"}
    roles = f"/kit/perm/members/{teacher.pk}/roles"

    def update(**extra: object) -> Any:  # Any: 응답(상태·헤더·JSON)
        call = rpc("tools/call", {"name": "update_booking", "arguments": change | extra})
        return post(claude, call, token=token)

    assert update().json()["result"]["structuredContent"]["status"] == "confirm_required"

    assert director.put(f"{roles}/viewer/", headers=HANBIT).status_code == 200
    assert director.delete(f"{roles}/staff/", headers=HANBIT).status_code == 200
    blocked = update()
    assert blocked.status_code == 200
    assert "WWW-Authenticate" not in blocked.headers
    result = blocked.json()["result"]
    assert (result["isError"], result["content"][0]["text"]) == (True, ROLE_BLOCKED)
    assert result["structuredContent"]["error"] == "insufficient_scope"

    assert director.put(f"{roles}/staff/", headers=HANBIT).status_code == 200
    asked = update().json()["result"]["structuredContent"]
    done = update(confirm_token=asked["confirm_token"]).json()["result"]
    assert done["isError"] is False
    with with_tenant(hanbit):
        assert Booking.objects.get(pk=booking.pk).memo == "보강 확정"
