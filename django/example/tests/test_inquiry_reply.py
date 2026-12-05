"""데모 시나리오 — 문의 답장 초안 → 다른 직원 승인 → 메일 발송(spec/modules/ai.md 「데모」).

상담 직원 A 가 「답장 초안」(fake 제공자 `reply.inquiry`)을 올리면 승인 큐에 pending 제안이 생긴다.
A 는 자기 제안을 승인하지 못하고(`self_approval`), 다른 상담 직원 B 가 웹 세션(최근 인증)에서
초안을 고쳐 승인하면 AI 주체가 메일 한 통을 보내고 문의를 닫는다. MCP 커넥터의 `reply_inquiry` 는
실행하지 않고 제안만 만든다 — 같은 토큰으로는 승인할 수 없다.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime

from booking.models import Inquiry, Student
from booking.notify import install_templates
from django.test import Client

from sandcorp_kit.ai import authored
from sandcorp_kit.ai.models import Proposal
from sandcorp_kit.ai.providers import FakeProvider
from sandcorp_kit.ai.slots import llm_provider
from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.auth.session import AUTH_AT
from sandcorp_kit.auth.testing import install_test_keys
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Membership, Tenant
from sandcorp_kit.notify.models import Message
from tests.mcp_helpers import kit_token, post, rpc
from tests.oauth import oauth_client
from tests.people import login, member
from tests.shared_rows import shared_fixture

HANBIT = {"X-Tenant": "hanbit"}
NOON = datetime(2026, 3, 10, 3, 0, tzinfo=UTC)
MCP = "https://api.academy.test/mcp"


@dataclass
class World:
    hanbit: Tenant
    alice: Membership
    bob: Membership
    inquiry: Inquiry


def _build_world() -> World:
    """DB 행을 모듈에서 한 번 만든다(`shared_rows.py`) — 시계·AI 제공자는 시험마다 건다."""
    with use_clock(FixedClock(NOON)), llm_provider.override({"fake": FakeProvider()}):
        hanbit = Tenant.objects.create(slug="hanbit", name="한빛")
        alice = member(hanbit, "alice", "counselor")
        bob = member(hanbit, "bob", "counselor")
        with with_tenant(hanbit):
            install_templates()
            kim = Student.objects.create(name="김하나", phone="01000000001", email="kim@x.test")
            inquiry = Inquiry.objects.create(student=kim, subject="보강", body="보강 언제예요?")
        return World(hanbit, alice, bob, inquiry)


@contextmanager
def _enter_world(world: World) -> Iterator[World]:
    with use_clock(FixedClock(NOON)), llm_provider.override({"fake": FakeProvider()}):
        yield world


world = shared_fixture(_build_world, _enter_world, name="world")


def fresh(m: Membership) -> Client:
    """방금 다시 인증한 웹 세션."""
    client = login(m)
    session = client.session
    session[AUTH_AT] = NOON.timestamp()
    session.save()
    return client


def approve(client: Client, pid: str, **body: object) -> dict[str, object]:
    response = client.post(
        f"/kit/ai/proposals/{pid}/approve", body, content_type="application/json", headers=HANBIT
    )
    data: dict[str, object] = response.json()
    data["_status"] = response.status_code
    return data


def test_the_ai_draft_request_keeps_the_inquiry_text_and_drops_name_and_contact(
    world: World,
) -> None:
    """전역 pii 이름(`body`)에 걸려 문의 내용이 `***` 로 사라지던 것 — 변수는 `message` 다."""
    provider = FakeProvider()
    with use_clock(FixedClock(NOON)), llm_provider.override({"fake": provider}):
        made = fresh(world.alice).post(f"/api/inquiries/{world.inquiry.pk}/draft", headers=HANBIT)
    assert made.status_code == 201, made.content
    sent = provider.requests[0].messages[0].content
    assert "보강 언제예요?" in sent and "***" not in sent
    assert [p for p in ("김하나", "kim@x.test", "01000000001") if p in sent] == []


def test_draft_then_other_staff_approves_and_mail_goes(world: World) -> None:
    alice, bob = fresh(world.alice), fresh(world.bob)
    with use_clock(FixedClock(NOON)):
        made = alice.post(f"/api/inquiries/{world.inquiry.pk}/draft", headers=HANBIT)
        assert made.status_code == 201, made.content
        proposal = made.json()
        assert (proposal["status"], proposal["ai_draft"], proposal["action"]) == (
            "pending",
            True,
            "inquiry.reply",
        )
        pid = str(proposal["id"])

        pending = bob.get("/kit/ai/proposals?filter[status]=pending", headers=HANBIT).json()
        assert [p["id"] for p in pending["data"]] == [pid]
        assert pending["data"][0]["preview"]["to"] == "김하나"

        mine = approve(alice, pid)
        assert (mine["_status"], mine["error"]) == (403, "self_approval")

        stale = login(world.bob)  # 최근 인증 없는 세션
        assert approve(stale, pid)["error"] == "reauth_required"

        done = approve(bob, pid, draft_text="김하나 님, 보강은 다음 주 화요일 7시입니다.")
    assert done["_status"] == 200, done
    assert (done["status"], done["edited"], done["decided_by_user"]) == (
        "executed",
        True,
        str(world.bob.user_id),
    )
    with with_tenant(world.hanbit):
        sent = Message.objects.get()
        assert sent.recipient == "kim@x.test"
        assert "보강은 다음 주 화요일 7시입니다." in sent.body
        answered = Inquiry.objects.get()
        assert answered.status == "answered"
        # 답장 필드는 AI 초안 배지 — 승인 때 고쳤으니 edited
        assert authored.badges(answered)["reply"]["edited"] is True
        assert AuditEvent.objects.filter(kind="security", meta__reason="self_approval").count() == 1


def test_reject_sends_nothing(world: World) -> None:
    alice, bob = fresh(world.alice), fresh(world.bob)
    with use_clock(FixedClock(NOON)):
        pid = alice.post(f"/api/inquiries/{world.inquiry.pk}/draft", headers=HANBIT).json()["id"]
        no_note = bob.post(
            f"/kit/ai/proposals/{pid}/reject", {}, content_type="application/json", headers=HANBIT
        )
        assert no_note.status_code == 400
        done = bob.post(
            f"/kit/ai/proposals/{pid}/reject",
            {"note": "금액 안내가 빠졌어요"},
            content_type="application/json",
            headers=HANBIT,
        ).json()
        again = approve(bob, pid)
    assert done["status"] == "rejected" and again["error"] == "proposal_conflict"
    with with_tenant(world.hanbit):
        assert not Message.objects.exists()


def test_mcp_tool_only_proposes_and_token_cannot_approve(world: World) -> None:
    install_test_keys()
    app = oauth_client("claude", scopes=("inquiry.read", "inquiry.reply"))
    token = kit_token(world.alice.user, app, world.hanbit, scope="inquiry.reply", resource=MCP)
    reader = kit_token(world.bob.user, app, world.hanbit, scope="inquiry.read", resource=MCP)
    claude = Client(headers=HANBIT)
    call = rpc(
        "tools/call",
        {"name": "reply_inquiry", "arguments": {"inquiry": world.inquiry.pk, "body": "화요일요"}},
    )
    with use_clock(FixedClock(NOON)):
        listed = post(claude, rpc("tools/list"), token=reader).json()["result"]["tools"]
        assert "reply_inquiry" not in [t["name"] for t in listed]
        assert post(claude, call, token=reader).status_code == 403  # 입구에서 거부 — 제안 0

        result = post(claude, call, token=token).json()["result"]["structuredContent"]
        assert result["status"] == "pending_approval"
        pid = result["proposal_id"]
        # 같은 토큰으로 승인 시도 — Bearer 결정은 거부
        by_token = claude.post(
            f"/kit/ai/proposals/{pid}/approve",
            {},
            content_type="application/json",
            headers={**HANBIT, "Authorization": f"Bearer {token}"},
        )
        assert by_token.status_code in (401, 403)
        assert approve(fresh(world.alice), pid)["error"] == "self_approval"
        done = approve(fresh(world.bob), pid)
    assert (done["status"], done["edited"]) == ("executed", False)
    with with_tenant(world.hanbit):
        proposal = Proposal.objects.get()
        assert (proposal.origin, proposal.requested_via) == ("mcp", "mcp")
        assert proposal.requested_scopes == ["inquiry.reply"]
        assert "화요일요" in Message.objects.get().body
        called = AuditEvent.objects.get(action="mcp.tool.called", meta__tool="reply_inquiry")
        assert called.meta["outcome"] == "pending_approval"
