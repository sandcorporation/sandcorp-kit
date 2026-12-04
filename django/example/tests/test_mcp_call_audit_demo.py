"""데모 시나리오 — 학원 앱이 MCP 호출 감사를 자기 장부로 대체한다(`MCP["CALL_AUDIT"]`).

쓰기 도구의 두 단계 확인(미리보기·실행)과 스코프 거부가 장부에 한 줄씩 남고, 읽기 도구는 남기지
않는다. 키트의 `mcp.tool.called` 행은 없고 스코프 거부 보안 기록은 그대로 남는다. 메모 원문은
`AUDIT_ARGS` 제한 때문에 장부에 가지 않는다.
"""

import json
from typing import Any

import pytest
from booking import call_audit
from booking.models import Booking, Course, Student
from django.test import Client

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.auth.testing import install_test_keys
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Tenant
from tests.mcp_helpers import base_mcp, kit_token, mcp_settings, post, rpc
from tests.oauth import oauth_client
from tests.people import member

pytestmark = pytest.mark.django_db

MCP = "https://api.academy.test/mcp"
MEMO = "학부모 요청 — 개인 사정이 길게 적힌 메모 원문"


def test_academy_ledger_replaces_the_kit_audit_row() -> None:
    install_test_keys()
    call_audit.LEDGER.clear()
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛 수학학원")
    director = member(hanbit, "director", "owner")
    with with_tenant(hanbit):
        booking = Booking.objects.create(
            course=Course.objects.create(name="수학 1반", instructor=director),
            student=Student.objects.create(name="가상 학생", phone="010-0000-0001"),
        )
    app = oauth_client("claude", scopes=("booking.read", "booking.update"))
    token = kit_token(director.user, app, hanbit, scope="booking.read booking.update", resource=MCP)
    claude = Client(headers={"X-Tenant": "hanbit"})

    def call(name: str, **arguments: object) -> dict[str, Any]:  # Any: JSON 응답
        body: dict[str, Any] = post(
            claude, rpc("tools/call", {"name": name, "arguments": arguments}), token=token
        ).json()
        return body

    mcp = {
        **base_mcp(),
        "CALL_AUDIT": "booking.call_audit",
        "AUDIT_ARGS": {"update_booking": ["id"], "*": []},
    }
    with mcp_settings(mcp, [MCP]):
        assert call("list_bookings")["result"]["isError"] is False  # 읽기 — 장부 줄 없음
        change = {"id": booking.pk, "memo": MEMO}
        asked = call("update_booking", **change)["result"]["structuredContent"]
        done = call("update_booking", confirm_token=asked["confirm_token"], **change)
        assert done["result"]["isError"] is False
        proposed = post(
            claude,
            rpc("tools/call", {"name": "reply_inquiry", "arguments": {"inquiry": 1, "body": "x"}}),
            token=token,
        )
        assert proposed.status_code == 403  # inquiry.reply 스코프가 없다

    assert [(line["tool"], line["stage"], line["outcome"]) for line in call_audit.LEDGER] == [
        ("update_booking", "preview", "confirm_issued"),
        ("update_booking", "call", "ok"),
        ("reply_inquiry", "propose", "denied"),
    ]
    assert all(line["actor"] == str(director.user_id) for line in call_audit.LEDGER)
    assert MEMO not in json.dumps(call_audit.LEDGER, ensure_ascii=False)  # 제한 밖 값 원문 없음
    assert call_audit.LEDGER[0]["args"] == {
        "id": booking.pk,
        "memo": {"len": len(MEMO)},
        "starts_at": {"len": 0},
    }
    assert not AuditEvent.objects.filter(action="mcp.tool.called").exists()
    assert AuditEvent.objects.filter(kind="security", action="inquiry.reply").count() == 1
