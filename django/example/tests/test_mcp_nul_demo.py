"""데모 시나리오 — NUL 이 든 인자를 보내도 감사가 빠지지 않고 응답이 500 이 되지 않는다(#141).

PostgreSQL 은 NUL 을 `text`·`jsonb` 에 저장하지 못한다. 키트 감사 행은 NUL 을 `\\u0000` 으로 바꿔
남기고, 승인 큐 제안(`reply_inquiry`)은 승인 뒤 그대로 실행되는 값이라 바꾸지 않고 거부한다.
"""

from typing import Any

import pytest
from booking.models import Booking, Course, Inquiry, Student
from django.test import Client

from sandcorp_kit.ai.models import Proposal
from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.auth.testing import install_test_keys
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Tenant
from tests.mcp_helpers import kit_token, post, rpc
from tests.oauth import oauth_client
from tests.people import member

pytestmark = pytest.mark.django_db

MCP = "https://api.academy.test/mcp"
NUL = "\x00"


def _call(claude: Client, token: str, name: str, **arguments: object) -> dict[str, Any]:
    response = post(claude, rpc("tools/call", {"name": name, "arguments": arguments}), token=token)
    assert response.status_code == 200
    body: dict[str, Any] = response.json()
    return body


def test_nul_arguments_keep_audit_and_response_contract() -> None:
    install_test_keys()
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛 수학학원")
    director = member(hanbit, "director", "owner")
    with with_tenant(hanbit):
        booking = Booking.objects.create(
            course=Course.objects.create(name="수학 1반", instructor=director),
            student=Student.objects.create(name="가상 학생", phone="010-0000-0001"),
        )
        inquiry = Inquiry.objects.create(
            student=booking.student, subject="보강", body="보강 언제예요?"
        )
    app = oauth_client("claude", scopes=("booking.read", "booking.update", "inquiry.reply"))
    token = kit_token(
        director.user, app, hanbit, scope="booking.read booking.update inquiry.reply", resource=MCP
    )
    claude = Client(headers={"X-Tenant": "hanbit"})

    # 확인 미리보기 — 키트 감사 행 1건, 값은 `\u0000` 로.
    asked = _call(claude, token, "update_booking", id=booking.pk, memo=f"메모{NUL}끝")
    assert asked["result"]["structuredContent"]["status"] == "confirm_required"
    # 승인 큐 제안 — 저장하지 못하는 값이라 거부(500 아님), 제안 행 없음.
    refused = _call(claude, token, "reply_inquiry", inquiry=inquiry.pk, body=f"답{NUL}장")
    assert refused["result"]["isError"] is True
    assert refused["result"]["structuredContent"]["error"] == "invalid_args"
    # 인자 검사 실패 — 허용 목록 밖 키에 NUL.
    invalid = _call(claude, token, "reply_inquiry", inquiry=inquiry.pk, **{f"x{NUL}": 1})
    assert invalid["error"]["data"]["error"] == "invalid_args"

    rows = AuditEvent.objects.filter(action="mcp.tool.called")
    got = sorted((e.meta["tool"], e.meta["outcome"]) for e in rows)
    assert got == [
        ("reply_inquiry", "invalid_args"),  # 인자 검사 실패
        ("reply_inquiry", "tool_error"),  # 제안 거부(`invalid_args` 오류)
        ("update_booking", "confirm_issued"),
    ]
    assert NUL not in str(list(AuditEvent.objects.values_list("meta", flat=True)))
    kept = rows.get(meta__outcome="invalid_args").meta["args"]
    assert kept == {"inquiry": "***", "x\\u0000": "***"}  # 키의 NUL 은 `\\u0000` 6글자로
    with with_tenant(hanbit):
        assert not Proposal.objects.exists()
