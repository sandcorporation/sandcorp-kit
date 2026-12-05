"""데모 시나리오 12번 — 문의함 한 바퀴(설계 7절, fake 알림·메일).

익명 접수(honeypot 비움) → DB 열은 암호문 → 직원 접수 알림 1건(개인정보 없음) → 같은 IP 한도 429
→ honeypot 채움은 응답이 같고 저장 0 → 알림이 실패해도 접수 성공 → 직원 목록은 마스킹 값(접속기록
`view`)·스코프 없으면 403·이름 검색 400 → 본문 원문은 사유와 함께만(`reveal`) → 직원 A 의 AI 초안
→ A 본인 승인 거부 → 직원 B 승인 → 모듈 `reply` 로 메일 1통(같은 승인 재실행도 1통) → `close` →
키 하나를 잃어도 목록은 깨지지 않고 처리해도 암호문 그대로 → 1년 지난 문의 파기: 알림 메시지·
`AiRun` 입력·출력·`Proposal.payload`·`draft_text` 사본까지 지워지고 기록에 개인정보가 없다.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any, cast

import pytest
from booking import inquiries
from booking.notify import install_templates
from django.conf import LazySettings
from django.core import mail
from django.core.management import call_command
from django.db import connection
from django.test import Client

from sandcorp_kit.ai.models import AiRun, Proposal
from sandcorp_kit.ai.providers import FakeProvider
from sandcorp_kit.ai.slots import llm_provider
from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.auth.session import AUTH_AT
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.encfields import UNREADABLE_MARKER
from sandcorp_kit.core.models import Membership, Tenant
from sandcorp_kit.inquiry import retention as inquiry_retention
from sandcorp_kit.inquiry.models import Inquiry
from sandcorp_kit.inquiry.service import reply
from sandcorp_kit.notify.models import Message
from sandcorp_kit.privacy import ledger_fake, retention
from sandcorp_kit.privacy.models import AccessLog, PurgeLog
from tests.inquiry_helpers import BODY, EMAIL, NAME, PHONE, PLAIN, lost_k1, principal, store
from tests.mail import failing_mail
from tests.people import login, member

pytestmark = pytest.mark.django_db

HANBIT = {"X-Tenant": "hanbit"}
NOON = datetime(2026, 3, 10, 3, 0, tzinfo=UTC)
LATER = NOON + timedelta(days=100)  # 1년이 지난 것은 첫 문의뿐
VISITOR, SPAMMER = "203.0.113.7", "203.0.113.8"
FORM = {"name": NAME, "email": EMAIL, "phone": PHONE, "body": BODY, "kind": "general"}
SEALED = ("name", "email", "phone", "body")


class World:
    def __init__(self) -> None:
        self.hanbit = Tenant.objects.create(slug="hanbit", name="한빛")
        self.alice = member(self.hanbit, "alice", "inquiry_desk")
        self.bob = member(self.hanbit, "bob", "inquiry_desk")
        self.outsider = member(self.hanbit, "carol", "viewer")
        with with_tenant(self.hanbit):
            install_templates()


@pytest.fixture
def world(settings: LazySettings) -> World:
    kit: dict[str, Any] = dict(cast("dict[str, Any]", settings.SANDCORP_KIT))
    inquiry: dict[str, Any] = dict(kit["INQUIRY"])
    inquiry["LIMIT"] = {"ALLOW_ATOMIC": True, "WINDOW": 900, "MAX": 2}  # 시험의 바깥 atomic 허용
    settings.SANDCORP_KIT = {**kit, "INQUIRY": inquiry, "AI": {**kit["AI"], "STORE_INPUT": True}}
    return World()


def fresh(m: Membership) -> Client:
    """방금 다시 인증한 웹 세션."""
    client = login(m)
    session = client.session
    session[AUTH_AT] = NOON.timestamp()
    session.save()
    return client


def submit(client: Client, ip: str, **extra: str) -> Any:
    return client.post(
        "/kit/inquiry/submit/",
        {**FORM, **extra},
        content_type="application/json",
        headers=HANBIT,
        REMOTE_ADDR=ip,
    )


def sealed(pk: str) -> tuple[str, ...]:
    with connection.cursor() as cursor:
        cursor.execute(f"SELECT {', '.join(SEALED)} FROM kit_inquiry_inquiry WHERE id = %s", [pk])
        return tuple(cursor.fetchone())


def drain() -> None:
    call_command("kit_worker", "--once", "--id", "w", stdout=None)
    call_command("kit_worker", "--once", "--id", "w", stdout=None)


def test_inquiry_round_trip(world: World) -> None:
    anonymous, alice, bob = Client(), fresh(world.alice), fresh(world.bob)
    with use_clock(FixedClock(NOON)), llm_provider.override({"fake": FakeProvider()}):
        # 1. 익명 접수 — 응답은 번호 없이 received, DB 열은 암호문
        done = submit(anonymous, VISITOR, website="")
        assert (done.status_code, done.json()) == (201, {"status": "received"})
        with with_tenant(world.hanbit):
            first = Inquiry.objects.get()
        assert all(value.startswith("enc1:") for value in sealed(first.pk))
        assert not [p for p in PLAIN if any(p in value for value in sealed(first.pk))]

        # 2. 직원 알림 1건 — 제목·본문에 이름·연락처·본문 조각이 없다
        drain()
        (alert,) = [m for m in mail.outbox if m.to == ["desk@example.com"]]
        text = f"{alert.subject}\n{alert.body}"
        assert first.pk in text and not [p for p in (*PLAIN, "수업") if p in text]

        # 3. 알림 어댑터가 실패해도 접수는 성공(두 번째 접수), 같은 IP 가 한도를 넘기면 429
        with failing_mail([ConnectionResetError("SMTP 끊김")] * 3):
            second = submit(anonymous, VISITOR)
            drain()
        assert second.status_code == 201
        over = submit(anonymous, VISITOR)
        assert over.status_code == 429 and int(over["Retry-After"]) > 0
        assert over.json()["error"] == "rate_limited"

        # 4. honeypot 채움 — 응답은 같고 저장 0(다른 IP, 시도에는 셈)
        trap = submit(anonymous, SPAMMER, website="http://spam.test")
        assert (trap.status_code, trap.json()) == (201, {"status": "received"})
        with with_tenant(world.hanbit):
            assert Inquiry.objects.count() == 2

        # 5. 직원 목록 — 마스킹 값(본문 포함)·접속기록 view 한 줄, 스코프 없으면 403, 이름 검색 400
        listed = alice.get("/kit/inquiry/", headers=HANBIT)
        assert listed.status_code == 200
        shown = {item["id"]: item for item in listed.json()["items"]}
        assert first.pk in shown and len(shown) == 2
        dump = str(shown)
        assert not [p for p in PLAIN if p in dump] and shown[first.pk]["body"] != BODY
        with with_tenant(world.hanbit):
            assert AccessLog.objects.filter(action="view").count() == 1
        assert fresh(world.outsider).get("/kit/inquiry/", headers=HANBIT).status_code == 403
        by_name = alice.get("/kit/inquiry/", {"filter[name]": NAME}, headers=HANBIT)
        assert by_name.status_code == 400

        # 6. 원문은 사유와 함께만 — 사유가 없으면 거부, 있으면 접속기록 reveal 한 줄
        draft_url = f"/api/kit-inquiries/{first.pk}/draft"
        no_reason = alice.post(draft_url, {}, content_type="application/json", headers=HANBIT)
        assert no_reason.status_code == 400
        with with_tenant(world.hanbit):
            assert not AccessLog.objects.filter(action="reveal").exists()
        made = alice.post(
            draft_url, {"reason": "답장 초안"}, content_type="application/json", headers=HANBIT
        )
        assert made.status_code == 201, made.content
        proposal_id = made.json()["id"]
        with with_tenant(world.hanbit):
            assert AccessLog.objects.filter(action="reveal").count() == 1
            run = AiRun.objects.get()
            # AI 입력에는 본문만 — 이름·연락처는 없다
            assert BODY in run.input_text and not [
                p for p in (NAME, EMAIL, PHONE) if p in run.input_text
            ]

        # 7. A 본인은 승인할 수 없고, 다른 직원 B 가 승인하면 모듈 reply 로 메일 한 통
        approve = f"/kit/ai/proposals/{proposal_id}/approve"
        mine = alice.post(approve, {}, content_type="application/json", headers=HANBIT)
        assert (mine.status_code, mine.json()["error"]) == (403, "self_approval")
        edited = "홍길동 님, 시간표는 월·수 7시입니다."
        executed = bob.post(
            approve, {"draft_text": edited}, content_type="application/json", headers=HANBIT
        )
        assert (executed.status_code, executed.json()["status"]) == (200, "executed")
        drain()
        (sent,) = [m for m in mail.outbox if m.to == [EMAIL]]
        assert edited in str(sent.body)
        with with_tenant(world.hanbit):
            row = Inquiry.objects.get(pk=first.pk)
            assert (row.status, row.handled_by) == (
                "answered",
                f"proposal:{proposal_id}",
            )  # 실행 주체
            # 같은 승인 재실행(호출자 키 = 승인 id)도 새 메일 없이 앞 결과
            who = principal(world.hanbit, "inquiry.handle", sub="proposal:" + proposal_id)
            again = reply(who, first.pk, edited, idempotency_key=proposal_id)
            assert again.message.pk == row.reply_message_id
        drain()
        assert len([m for m in mail.outbox if m.to == [EMAIL]]) == 1

        # 8. 닫기
        closed = alice.post(f"/kit/inquiry/{first.pk}/close", headers=HANBIT)
        assert (closed.status_code, closed.json()["status"]) == (200, "closed")

        # 9. 키 하나를 잃어도 목록은 깨지지 않고 표지, 그 행을 처리해도 암호문 그대로
        lost = store(world.hanbit)
        before = sealed(lost)
        with lost_k1():
            seen = alice.get("/kit/inquiry/", headers=HANBIT)
            assert seen.status_code == 200
            row_seen = {item["id"]: item for item in seen.json()["items"]}[lost]
            assert row_seen["name"] == UNREADABLE_MARKER and row_seen["kind"] == "general"
            assert alice.post(f"/kit/inquiry/{lost}/answer", headers=HANBIT).status_code == 200
        assert sealed(lost) == before

        # 10. 접수 1년 지난 문의 파기 — 알림 메시지·AI 사본까지, 기록에 개인정보 없음
        with with_tenant(world.hanbit):
            Inquiry.objects.filter(pk=first.pk).update(received_at=NOON - timedelta(days=400))
            assert Message.objects.filter(related_id=first.pk).exists()
            assert Proposal.objects.get().payload and AiRun.objects.get().output
            assert retention.run_policy(inquiry_retention.policy(), LATER) == 1
            assert not Inquiry.objects.filter(pk=first.pk).exists()
            assert not Message.objects.filter(related_id=first.pk).exists()
            proposal, run = Proposal.objects.get(), AiRun.objects.get()
            assert (proposal.payload, proposal.draft_text) == ({}, "")
            assert (run.input_text, run.output) == ("", None)
            assert Inquiry.objects.filter(pk=lost).exists()  # 다른 문의는 그대로
            kept = [
                str(list(AuditEvent.objects.values())),
                str(list(AccessLog.objects.values())),
                str(list(PurgeLog.objects.values())),
                "".join(line.dumps() for line in ledger_fake.LINES),
            ]
        leaked = [p for p in (*PLAIN, edited) if any(p in dump for dump in kept)]
        assert leaked == []
        models = {link.model for line in ledger_fake.LINES for link in line.links}
        assert {Proposal._meta.label, AiRun._meta.label, Message._meta.label} <= models
    assert inquiries.KIT_REF == "kit_inquiry"
