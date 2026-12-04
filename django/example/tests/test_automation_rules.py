"""데모 시나리오 — 자동화 규칙 넷(spec/modules/ai.md 「데모」).

원장이 규칙 넷을 깐다. 새 예약은 사람 손 없이 분류되고(auto), 미납·결석은 AI 초안이 승인 큐에
올라 다른 원장이 승인해야 메일이 나가며(규칙 owner 본인은 승인 못 함), 일일 요약은 주기 작업이
쏜 이벤트로 auto 실행된다. 규칙을 끄면 더 걸리지 않는다.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from booking import automation, jobs
from booking.models import Booking, Course, DailySummary, Student
from booking.notify import install_templates
from django.test import Client

from sandcorp_kit.ai import authored, rules
from sandcorp_kit.ai.models import Proposal, Rule, RuleRun
from sandcorp_kit.ai.providers import FakeProvider, LlmResponse, Usage
from sandcorp_kit.ai.slots import llm_provider
from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.auth.session import AUTH_AT
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Membership, Tenant
from sandcorp_kit.core.principal import SESSION_ISSUER, Principal
from sandcorp_kit.jobs.registry import JobContext
from sandcorp_kit.notify.models import Message
from sandcorp_kit.perm.effective import membership_scopes
from tests.people import login, member
from tests.shared_rows import shared_fixture

HANBIT = {"X-Tenant": "hanbit"}
NOON = datetime(2026, 3, 10, 3, 0, tzinfo=UTC)


@dataclass
class World:
    hanbit: Tenant
    director: Membership
    deputy: Membership
    kim: Student
    course: Course
    clock: FixedClock
    fake: FakeProvider
    rules: list[Rule]


def web(m: Membership) -> Principal:
    return Principal(
        iss=SESSION_ISSUER,
        sub=str(m.user_id),
        kind="user",
        via="web",
        user_id=str(m.user_id),
        tenant_id=m.tenant_id,
        membership_id=m.pk,
        scopes=membership_scopes(m.pk),
    )


def _build_world() -> World:
    """DB 행을 모듈에서 한 번 만든다(`shared_rows.py`) — 시계·AI 제공자·테넌트는 시험마다 건다."""
    clock = FixedClock(NOON)
    fake = FakeProvider()
    with use_clock(clock), llm_provider.override({"fake": fake}):
        hanbit = Tenant.objects.create(slug="hanbit", name="한빛")
        director = member(hanbit, "director", "admin")
        deputy = member(hanbit, "deputy", "admin")
        with with_tenant(hanbit):
            install_templates()
            kim = Student.objects.create(name="김하나", phone="01000000001", email="kim@x.test")
            course = Course.objects.create(name="수학")
            installed = automation.install_rules(web(director))
            return World(hanbit, director, deputy, kim, course, clock, fake, installed)


@contextmanager
def _enter_world(world: World) -> Iterator[World]:
    world.clock, world.fake = FixedClock(NOON), FakeProvider()
    with (
        use_clock(world.clock),
        llm_provider.override({"fake": world.fake}),
        with_tenant(world.hanbit),
    ):
        yield world


world = shared_fixture(_build_world, _enter_world, name="world")


def fresh(m: Membership, at: datetime = NOON) -> Client:
    client = login(m)
    session = client.session
    session[AUTH_AT] = at.timestamp()
    session.save()
    return client


def approve(client: Client, pid: str) -> tuple[int, dict[str, object]]:
    response = client.post(
        f"/kit/ai/proposals/{pid}/approve", {}, content_type="application/json", headers=HANBIT
    )
    return response.status_code, response.json()


def ctx(w: World, key: str, at: datetime) -> JobContext:
    return JobContext(key=key, tenant=w.hanbit, scheduled_for=at, attempt=1)


def test_install_is_idempotent(world: World) -> None:
    assert [r.name for r in world.rules] == [
        "신규 예약 분류",
        "미납 독촉 초안",
        "결석 연락 초안",
        "일일 요약",
    ]
    assert [r.mode for r in world.rules] == ["auto", "approve", "approve", "auto"]
    assert automation.install_rules(web(world.director)) == world.rules


def test_new_booking_is_classified_without_human(world: World) -> None:
    world.fake.script(
        LlmResponse("{}", Usage(input=9, output=3), "demo-small", json={"label": "trial"})
    )
    booking = Booking.objects.create(course=world.course, student=world.kim, memo="체험 희망")
    assert RuleRun.objects.filter(event=automation.CREATED).count() == 1
    rules.process_due()
    booking.refresh_from_db()
    assert booking.tag == "trial"
    proposal = Proposal.objects.get()
    assert (proposal.status, proposal.decision_kind, proposal.rule_id) == (
        "executed",
        "auto",
        world.rules[0].pk,
    )
    assert authored.badges(booking)["tag"]["edited"] is False
    event = AuditEvent.objects.get(action="booking.updated", target_id=str(booking.pk))
    assert event.meta["approved_by"] == f"auto(rule={world.rules[0].pk})" and event.meta["ai_draft"]
    # 확정 예약으로 바로 만들면 조건(status=requested)이 맞지 않는다
    Booking.objects.create(course=world.course, student=world.kim, status="confirmed")
    assert RuleRun.objects.count() == 1


def test_unknown_label_falls_back_to_other(world: World) -> None:
    booking = Booking.objects.create(course=world.course, student=world.kim)
    rules.process_due()
    booking.refresh_from_db()
    assert booking.tag == "other"


def test_unpaid_reminder_needs_another_director(world: World) -> None:
    rules.set_rule(web(world.director), world.rules[0].pk, enabled=False)  # 분류는 빼고 본다
    booking = Booking.objects.create(course=world.course, student=world.kim)
    later = NOON + timedelta(days=1, hours=1)
    world.clock.advance((later - NOON).total_seconds())
    assert jobs.unpaid_rule(ctx(world, "booking.unpaid_rule", later)) == "fired=1"
    assert jobs.unpaid_rule(ctx(world, "booking.unpaid_rule", later)) == "fired=0"  # 예약마다 한 번
    rules.process_due()
    proposal = Proposal.objects.get(action_key="booking.remind_unpaid")
    assert proposal.status == "pending" and proposal.draft_text != ""
    assert Message.objects.count() == 0
    status, body = approve(fresh(world.director, later), proposal.pk)
    assert (status, body["error"]) == (403, "self_approval")
    status, body = approve(fresh(world.deputy, later), proposal.pk)
    assert (status, body["status"]) == (200, "executed")
    [mail] = Message.objects.all()
    assert (mail.template.key, mail.recipient) == ("booking.unpaid", "kim@x.test")
    assert mail.related_id == str(booking.pk)


def test_absent_contact_draft_goes_after_approval(world: World) -> None:
    booking = Booking.objects.create(course=world.course, student=world.kim, status="confirmed")
    automation.mark_absent(web(world.director), booking.pk)
    automation.mark_absent(web(world.director), booking.pk)  # 두 번 눌러도 한 번
    rules.process_due()
    proposal = Proposal.objects.get(action_key="booking.contact_absent")
    assert proposal.status == "pending"
    status, body = approve(fresh(world.deputy), proposal.pk)
    assert (status, body["status"]) == (200, "executed")
    assert [m.template.key for m in Message.objects.all()] == ["booking.absent"]


def test_daily_summary_job_writes_ai_summary(world: World) -> None:
    at = NOON
    assert jobs.daily_rule(ctx(world, "booking.daily_rule", at)) == "fired=1"
    assert jobs.daily_rule(ctx(world, "booking.daily_rule", at)) == "fired=0"  # 같은 회차
    rules.process_due()
    summary = DailySummary.objects.get()
    assert summary.text != ""
    assert authored.badges(summary)["text"]["ai_run"] is not None


def test_rules_screen_and_toggle_off(world: World) -> None:
    director = fresh(world.director)
    listed = director.get("/kit/ai/rules", headers=HANBIT).json()["data"]
    assert {r["name"] for r in listed} == {r.name for r in world.rules}
    classify = world.rules[0]
    off = director.patch(
        f"/kit/ai/rules/{classify.pk}",
        {"enabled": False},
        content_type="application/json",
        headers=HANBIT,
    )
    assert off.status_code == 200
    Booking.objects.create(course=world.course, student=world.kim)
    assert RuleRun.objects.count() == 0
