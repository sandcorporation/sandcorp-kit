"""문의함 위의 AI 답장 어댑터(`booking/inquiries.py`)와 데모 화면.

모듈은 AI 를 모른다 — 어댑터가 본문 원문을 사유와 함께 열어 초안을 올리고, 승인되면 모듈 `reply`
를 부른다. 사본(`AiRun`·`Proposal`)을 만드는 어댑터와 그 파기 연결(`LINKS`)은 한 쌍이다.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import pytest
from booking import inquiries
from booking.notify import install_templates
from django.conf import LazySettings
from django.core import mail
from django.core.management import call_command

from sandcorp_kit.ai.models import AiRun, Proposal
from sandcorp_kit.ai.providers import FakeProvider
from sandcorp_kit.ai.slots import llm_provider
from sandcorp_kit.auth.session import AUTH_AT
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import InvalidArgs, NeedsHuman, NotPermitted
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.inquiry import retention as inquiry_retention
from sandcorp_kit.inquiry.models import Inquiry
from sandcorp_kit.inquiry.retention import LINKS
from sandcorp_kit.inquiry.service import Submission
from sandcorp_kit.privacy import retention
from sandcorp_kit.privacy.models import AccessLog
from tests.inquiry_helpers import BODY, EMAIL, NAME, PHONE, lost_k1, principal, received, store
from tests.people import login, member

pytestmark = pytest.mark.django_db

HANBIT = {"X-Tenant": "hanbit"}
NOON = datetime(2026, 3, 10, 3, 0, tzinfo=UTC)
IP = "203.0.113.20"
DESK = ("inquiry.handle", "inquiry.read", "privacy.reveal")


@dataclass
class World:
    hanbit: Tenant


@pytest.fixture
def world(settings: LazySettings) -> Iterator[World]:
    kit: dict[str, Any] = dict(cast("dict[str, Any]", settings.SANDCORP_KIT))
    inquiry: dict[str, Any] = dict(kit["INQUIRY"])
    inquiry["LIMIT"] = {"ALLOW_ATOMIC": True, "MAX": 100}
    settings.SANDCORP_KIT = {**kit, "INQUIRY": inquiry}
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛")
    with with_tenant(hanbit):
        install_templates()
    with use_clock(FixedClock(NOON)), llm_provider.override({"fake": FakeProvider()}):
        yield World(hanbit)


def old_inquiry(world: World, *, age: int = 400) -> Inquiry:
    row = received(Submission(name=NAME, email=EMAIL, phone=PHONE, body=BODY), ip=IP)
    Inquiry.objects.filter(pk=row.pk).update(received_at=NOON - timedelta(days=age))
    return row


def desk(world: World, *scopes: str) -> Principal:
    return principal(world.hanbit, *(scopes or DESK), sub="7")


# --- 초안 ---


def test_draft_refuses_without_scope_reason_or_a_readable_body(world: World) -> None:
    with with_tenant(world.hanbit):
        row = old_inquiry(world)
        with pytest.raises(NotPermitted):  # 원문을 열 스코프가 없다
            inquiries.draft_kit_reply(
                desk(world, "inquiry.handle", "inquiry.read"), row.pk, reason="답장"
            )
        with pytest.raises(NotPermitted):  # 처리 스코프가 없다
            inquiries.draft_kit_reply(desk(world, "privacy.reveal"), row.pk, reason="답장")
        with pytest.raises(InvalidArgs):  # 사유 없이는 열지 않는다
            inquiries.draft_kit_reply(desk(world), row.pk, reason="  ")
        lost = store(world.hanbit)
        with lost_k1(), pytest.raises(NeedsHuman):  # 키를 잃은 본문은 AI 에 가지 않는다
            inquiries.draft_kit_reply(desk(world), lost, reason="답장")
        assert not AiRun.objects.exists() and not Proposal.objects.exists()


def test_draft_sends_only_the_body_to_the_model(world: World) -> None:
    with with_tenant(world.hanbit):
        row = old_inquiry(world)
        proposal = inquiries.draft_kit_reply(desk(world), row.pk, reason="답장 초안")
        run = AiRun.objects.get()
        assert run.input_ref == f"{inquiries.KIT_REF}:{row.pk}"
        assert (proposal.target_type, proposal.target_id) == ("kit_inquiry.inquiry", row.pk)
        assert proposal.payload["inquiry"] == row.pk
        assert NAME not in str(proposal.reason) and EMAIL not in str(proposal.payload)


def contact_only(world: World) -> Inquiry:
    return received(Submission(name=NAME, contact="카톡 hong_gd / 내선 12", body=BODY), ip=IP)


def test_open_contact_needs_a_reason_and_the_contact_scope_and_logs_one_reveal_line(
    world: World,
) -> None:
    with with_tenant(world.hanbit):
        row = contact_only(world)
        reader = (*DESK, "inquiry.read_contact")
        with pytest.raises(InvalidArgs):
            inquiries.open_contact(desk(world, *reader), row.pk, reason=" ")
        with pytest.raises(InvalidArgs):  # 연락처 스코프가 없으면 열 수 있는 칸이 아니다
            inquiries.open_contact(desk(world), row.pk, reason="전화 회신")
        assert inquiries.open_contact(desk(world, *reader), row.pk, reason="전화 회신") == (
            "카톡 hong_gd / 내선 12"
        )
        (line,) = AccessLog.objects.filter(action="reveal")
        assert line.detail == {"fields": ["contact"]} and "hong_gd" not in repr(line.detail)


def test_the_contact_screen_endpoint_opens_the_text_with_a_reason_only(world: World) -> None:
    with with_tenant(world.hanbit):
        row = contact_only(world)
    staff = login(member(world.hanbit, "alice", "inquiry_desk"))
    url = f"/api/kit-inquiries/{row.pk}/contact"
    refused = staff.post(url, {"reason": ""}, content_type="application/json", headers=HANBIT)
    assert refused.status_code == 400
    opened = staff.post(
        url, {"reason": "전화 회신"}, content_type="application/json", headers=HANBIT
    )
    assert (opened.status_code, opened.json()) == (200, {"contact": "카톡 hong_gd / 내선 12"})


# --- 승인 큐 ---


def test_rejecting_the_draft_sends_nothing(world: World) -> None:
    alice, bob = (
        member(world.hanbit, "alice", "inquiry_desk"),
        member(world.hanbit, "bob", "inquiry_desk"),
    )
    with with_tenant(world.hanbit):
        row = old_inquiry(world)
    client = login(alice)
    made = client.post(
        f"/api/kit-inquiries/{row.pk}/draft",
        {"reason": "답장 초안"},
        content_type="application/json",
        headers=HANBIT,
    )
    assert made.status_code == 201
    judge = login(bob)
    session = judge.session
    session[AUTH_AT] = NOON.timestamp()
    session.save()
    done = judge.post(
        f"/kit/ai/proposals/{made.json()['id']}/reject",
        {"note": "금액 안내가 빠졌어요"},
        content_type="application/json",
        headers=HANBIT,
    )
    assert done.json()["status"] == "rejected"
    call_command("kit_worker", "--once", "--id", "w", stdout=None)
    assert [m for m in mail.outbox if m.to == [EMAIL]] == []
    with with_tenant(world.hanbit):
        assert Inquiry.objects.get(pk=row.pk).status == "open"


# --- 파기 연결(사본을 만드는 어댑터와 한 쌍) ---


def purge(now: datetime) -> int:
    return retention.run_policy(inquiry_retention.policy(), now)


def test_the_adapter_registers_its_copy_link(world: World) -> None:
    assert inquiries.kit_copies in LINKS.all().values()


def test_copies_are_scrubbed_with_the_link_and_stay_without_it(world: World) -> None:
    with with_tenant(world.hanbit):
        unlinked, linked = old_inquiry(world), old_inquiry(world, age=0)
        for row in (unlinked, linked):
            inquiries.draft_kit_reply(desk(world), row.pk, reason="답장 초안")
        # 연결이 없으면 문의만 지워지고 사본이 남는다 — 어댑터가 연결을 등록해야 하는 까닭
        with LINKS.override({}, clear=True):
            assert purge(NOON) == 1
        assert not Inquiry.objects.filter(pk=unlinked.pk).exists()
        assert Proposal.objects.get(target_id=unlinked.pk).payload
        assert AiRun.objects.get(input_ref=f"kit_inquiry:{unlinked.pk}").output
        # 연결을 통하면 입력·출력·초안이 지워진다
        assert purge(NOON + timedelta(days=400)) == 1
        copy = Proposal.objects.get(target_id=linked.pk)
        assert (copy.payload, copy.draft_text) == ({}, "")
        run = AiRun.objects.get(input_ref=f"kit_inquiry:{linked.pk}")
        assert (run.input_text, run.output) == ("", None)


# --- 화면 ---


def test_the_public_form_has_a_hidden_honeypot_and_the_list_needs_a_scope(
    world: World, settings: LazySettings
) -> None:
    form = login(member(world.hanbit, "visitor", "viewer"))
    page = form.get("/inquiry", headers=HANBIT)
    html = page.content.decode()
    assert page.status_code == 200 and 'name="website"' in html and 'tabindex="-1"' in html
    assert 'name="body"' in html and 'name="kind"' in html and "<option" in html
    assert 'name="contact"' in html  # 이메일·전화 대신 연락처 글만 적어도 된다
    anonymous = form.__class__()
    assert anonymous.get("/inquiries", headers=HANBIT).status_code == 401
    assert form.get("/inquiries", headers=HANBIT).status_code == 403
    staff = login(member(world.hanbit, "alice", "inquiry_desk"))
    shown = staff.get("/inquiries", headers=HANBIT)
    assert shown.status_code == 200 and "/kit/inquiry/" in shown.content.decode()
    assert "/contact" in shown.content.decode()  # 이메일 없는 문의는 답장 단추 대신 연락처 열기
