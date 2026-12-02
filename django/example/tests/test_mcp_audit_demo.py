"""데모 시나리오 — 학원 앱이 MCP 호출 감사에 메모·답장 본문을 남기지 않는다.

`MCP["AUDIT_ARGS"]` 가 도구마다 값을 남길 인자(예약·문의 번호)만 정하고, 읽기 도구(목록)는
`AUDIT_READ_TOOLS="off"` 로 감사 행을 만들지 않는다. 쓰기·승인 제안은 그대로 한 줄씩 남는다.
"""

import copy
from datetime import UTC, datetime
from typing import Any, cast

import pytest
from booking.models import Booking, Course, Inquiry, Student
from django.conf import settings
from django.test import Client, override_settings

from sandcorp_kit.ai.models import Proposal
from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.auth.testing import install_test_keys
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Tenant
from tests.mcp import kit_token, post, rpc
from tests.oauth import oauth_client
from tests.people import member

pytestmark = pytest.mark.django_db

MCP = "https://api.academy.test/mcp"
MEMO = "학부모 요청 — 개인 사정이 길게 적힌 메모 원문"
REPLY = "화요일 오후 네 시에 보강합니다 — 답장 본문 원문"


def _call(claude: Client, token: str, name: str, **arguments: object) -> dict[str, Any]:
    body: dict[str, Any] = post(
        claude, rpc("tools/call", {"name": name, "arguments": arguments}), token=token
    ).json()
    return body


def test_audit_keeps_ids_and_drops_bodies() -> None:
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
    kit = copy.deepcopy(settings.SANDCORP_KIT)
    mcp = cast(dict[str, object], kit["MCP"])
    mcp["AUDIT_ARGS"] = {"update_booking": ["id"], "reply_inquiry": ["inquiry"], "*": []}
    mcp["AUDIT_READ_TOOLS"] = "off"
    claude = Client(headers={"X-Tenant": "hanbit"})
    with override_settings(SANDCORP_KIT=kit), use_clock(FixedClock(datetime.now(UTC))):
        assert _call(claude, token, "list_bookings")["result"]["isError"] is False
        change = {"id": booking.pk, "memo": MEMO}
        asked = _call(claude, token, "update_booking", **change)["result"]["structuredContent"]
        done = _call(
            claude, token, "update_booking", confirm_token=asked["confirm_token"], **change
        )
        assert done["result"]["isError"] is False
        proposed = _call(claude, token, "reply_inquiry", inquiry=inquiry.pk, body=REPLY)
        assert proposed["result"]["structuredContent"]["status"] == "pending_approval"
        refused = _call(claude, token, "reply_inquiry", inquiry=inquiry.pk, body="", extra=REPLY)
        assert refused["error"]["data"]["error"] == "invalid_args"

    calls = AuditEvent.objects.filter(action="mcp.tool.called")
    assert not calls.filter(meta__tool="list_bookings").exists()  # 읽기 성공은 남기지 않는다
    outcomes = sorted((e.meta["tool"], e.meta["outcome"]) for e in calls)  # 얼린 시계라 순서 없음
    assert outcomes == [
        ("reply_inquiry", "invalid_args"),
        ("reply_inquiry", "pending_approval"),
        ("update_booking", "confirm_issued"),
        ("update_booking", "ok"),
    ]
    ok = calls.get(meta__tool="update_booking", meta__outcome="ok")
    assert ok.meta["args"]["id"] == booking.pk and ok.meta["args"]["memo"] == {"len": len(MEMO)}
    stored = str(list(calls.values("meta"))) + str(
        list(AuditEvent.objects.filter(action__startswith="proposal").values("meta", "changes"))
    )
    assert MEMO not in stored and REPLY not in stored
    with with_tenant(
        hanbit
    ):  # 제안 행의 payload 는 승인 뒤 실행에 쓰는 업무 데이터다(감사가 아니다)
        assert Proposal.objects.get().payload["body"] == REPLY
