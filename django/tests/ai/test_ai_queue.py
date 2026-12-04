"""승인 큐 시험(spec/modules/ai.md 「승인 큐」) — 제안·결정·실행 재검사·멱등·경합.

동작은 데모 `inquiry.reply`(메일 한 통 + 문의 닫기)와 시험 전용 `test.booking_memo`
(객체 규칙 `OwnCourseOnly` 가 걸리는 예약 메모)를 쓴다.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime

import pytest
from booking import inquiries
from booking.models import Booking, Course, Inquiry, Student
from booking.notify import install_templates
from django.db import connection
from pydantic import BaseModel

from sandcorp_kit.ai import actions, queue
from sandcorp_kit.ai.actions import ActionContext, Payload
from sandcorp_kit.ai.models import Proposal
from sandcorp_kit.ai.providers import JSON
from sandcorp_kit.ai.signals import proposal_created, proposal_decided, proposal_executed
from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import InsufficientScope, InvalidArgs, KitError
from sandcorp_kit.core.models import Membership, Tenant
from sandcorp_kit.core.principal import SESSION_ISSUER, Principal
from sandcorp_kit.core.scoped import get_scoped, scoped_update
from sandcorp_kit.mcp.registry import Tool, ToolContext, register
from sandcorp_kit.notify.models import Message
from sandcorp_kit.perm.effective import membership_scopes
from sandcorp_kit.perm.models import Role, RoleAssignment
from tests import event_compat
from tests.people import member
from tests.shared_rows import shared_fixture

NOON = datetime(2026, 3, 10, 3, 0, tzinfo=UTC)


@dataclass
class World:
    tenant: Tenant
    director: Membership
    alice: Membership  # 상담 — 요청자
    bob: Membership  # 상담 — 다른 직원
    inquiry: Inquiry
    clock: FixedClock


def _build_world() -> World:
    """DB 행을 모듈에서 한 번 만든다(`shared_rows.py`) — 시계·테넌트 컨텍스트는 시험마다
    `_enter_world` 가 건다."""
    clock = FixedClock(NOON)
    with use_clock(clock):
        tenant = Tenant.objects.create(slug="hanbit", name="한빛")
        director = member(tenant, "director", "admin")
        alice = member(tenant, "alice", "counselor")
        bob = member(tenant, "bob", "counselor")
        with with_tenant(tenant):
            install_templates()
            kim = Student.objects.create(name="김하나", phone="01000000001", email="kim@x.test")
            inquiry = Inquiry.objects.create(student=kim, subject="보강", body="보강 언제예요?")
            return World(tenant, director, alice, bob, inquiry, clock)


@contextmanager
def _enter_world(world: World) -> Iterator[World]:
    world.clock = FixedClock(NOON)
    with use_clock(world.clock), with_tenant(world.tenant):
        yield world


world = shared_fixture(_build_world, _enter_world, name="world")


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


def token(m: Membership, *scopes: str, via: str = "mcp") -> Principal:
    held = membership_scopes(m.pk)
    return Principal(
        iss="https://auth.test",
        sub=f"u{m.user_id}",
        kind="user",
        via=via,  # type: ignore[arg-type]
        user_id=str(m.user_id),
        client_id="claude",
        tenant_id=m.tenant_id,
        membership_id=m.pk,
        scopes=frozenset(s for s in scopes if s in held),
    )


def reply(w: World, body: str = "다음 주 화요일입니다.", by: Membership | None = None) -> Proposal:
    return queue.propose(
        web(by or w.alice), "inquiry.reply", payload={"inquiry": w.inquiry.pk, "body": body}
    )


def regrant(m: Membership, role: str) -> None:
    RoleAssignment.objects.filter(membership=m).delete()
    RoleAssignment.objects.create(membership=m, role=Role.objects.get(key=role, tenant=None))


def mails() -> list[Message]:
    return list(Message.objects.order_by("created_at"))


def security(reason: str) -> int:
    return AuditEvent.objects.filter(kind="security", meta__reason=reason).count()


# ── 제안 ───────────────────────────────────────────────────────────────


def test_propose_records_requester_and_stays_pending(world: World) -> None:
    seen: list[str] = []
    proposal_created.connect(lambda sender, proposal, **_: seen.append(proposal.pk), weak=False)
    try:
        p = queue.propose(
            token(world.alice, "inquiry.reply", "booking.read"),
            "inquiry.reply",
            payload={"inquiry": world.inquiry.pk, "body": "초안"},
            origin="mcp",
        )
    finally:
        proposal_created.receivers.clear()
    assert seen == [p.pk]
    assert (p.status, p.origin, p.requested_via, p.requested_by_user) == (
        "pending",
        "mcp",
        "mcp",
        str(world.alice.user_id),
    )
    assert p.requested_scopes == ["booking.read", "inquiry.reply"]
    assert p.execution_key == p.pk and p.draft_text == "초안"
    assert p.target_type == "booking.inquiry" and p.target_id == str(world.inquiry.pk)
    assert p.expires_at > NOON and mails() == []


def test_propose_needs_action_scope_at_inlet(world: World) -> None:
    viewer = member(world.tenant, "viewer", "viewer")
    with pytest.raises(InsufficientScope):
        reply(world, by=viewer)
    assert not Proposal.objects.exists()


def test_propose_refuses_nul_the_payload_cannot_hold(world: World) -> None:
    """제안 payload 는 승인 뒤 그대로 실행되는 인자라 NUL 을 `\\u0000` 으로 바꿔 두지 않는다(#141).
    PostgreSQL 은 저장하지 못한다 — `DataError`(500) 대신 인자 거부, 제안 행은 없다."""
    with pytest.raises(InvalidArgs) as caught:
        reply(world, body="안녕\x00하세요")
    assert caught.value.fields == {"payload.body": ["nul"]}
    assert not Proposal.objects.exists()
    nested: Payload = {"inquiry": world.inquiry.pk, "body": "ok", "extra": [{"k\x00": 1}]}
    with pytest.raises(InvalidArgs) as caught:
        queue.propose(web(world.alice), "inquiry.reply", payload=nested)
    assert caught.value.fields == {"payload.extra.0.k": ["nul"]}


def test_nul_refusal_comes_after_the_permission_check(world: World) -> None:
    """권한 없는 요청자는 NUL 이 있어도 권한 거부(보안 기록 1건)를 받는다.
    `invalid_args` 가 먼저 가려 거부 기록이 안 남으면 안 된다(#141)."""
    viewer = member(world.tenant, "viewer", "viewer")
    with pytest.raises(InsufficientScope):
        reply(world, body="x\x00", by=viewer)
    assert security("scope") == 1 and not Proposal.objects.exists()
    client_only = Principal(iss="https://auth.test", sub="c1", kind="client", via="mcp")
    with pytest.raises(queue.SessionRequired):
        queue.propose(
            client_only, "inquiry.reply", payload={"inquiry": world.inquiry.pk, "body": "x\x00"}
        )
    assert security("requester") == 1 and not Proposal.objects.exists()


def test_decision_text_with_nul_is_refused_not_stored(world: World) -> None:
    """`approve(draft_text·note)`·`reject(note)` 도 같은 저장소에 쓴다 — 권한 뒤 `invalid_args`."""
    p = reply(world)
    with pytest.raises(InvalidArgs) as caught:
        queue.approve(web(world.bob), p.pk, draft_text="고친\x00문장")
    assert caught.value.fields == {"draft_text": ["nul"]}
    with pytest.raises(InvalidArgs) as caught:
        queue.approve(web(world.bob), p.pk, note="메모\x00")
    assert caught.value.fields == {"note": ["nul"]}
    with pytest.raises(InvalidArgs) as caught:
        queue.reject(web(world.bob), p.pk, note="x\x00")
    assert caught.value.fields == {"note": ["nul"]}
    assert Proposal.objects.get(pk=p.pk).status == "pending" and mails() == []
    # 권한이 없는 결정자는 NUL 이 있어도 권한 거부 — 보안 기록이 남는다.
    viewer = member(world.tenant, "viewer", "viewer")
    with pytest.raises(InsufficientScope):
        queue.reject(web(viewer), p.pk, note="x\x00")
    assert security("scope") == 1


# ── 결정 ───────────────────────────────────────────────────────────────


def test_other_staff_approves_and_mail_goes_once(world: World) -> None:
    decided: list[str] = []
    executed: list[str] = []
    proposal_decided.connect(
        lambda sender, proposal, **_: decided.append(proposal.status), weak=False
    )
    proposal_executed.connect(
        lambda sender, proposal, **_: executed.append(proposal.status), weak=False
    )
    try:
        p = queue.approve(web(world.bob), reply(world).pk)
    finally:
        proposal_decided.receivers.clear()
        proposal_executed.receivers.clear()
    assert (p.status, p.decided_by_user, p.decision_kind) == (
        "executed",
        str(world.bob.user_id),
        "human",
    )
    assert decided == ["approved"] and executed == ["executed"]
    assert [m.recipient for m in mails()] == ["kim@x.test"]
    assert "다음 주 화요일입니다." in mails()[0].body
    assert get_scoped(Inquiry, world.inquiry.pk).status == "answered"
    # 실행 주체는 AI, 감사에 승인자·요청자가 함께
    change = AuditEvent.objects.get(kind="change", target_type="inquiry", action="inquiry.updated")
    assert change.actor_kind == "ai"
    assert change.meta["approved_by"] == str(world.bob.user_id)
    assert change.meta["requested_by"] == str(world.alice.user_id)


def test_edited_draft_goes_into_payload(world: World) -> None:
    p = queue.approve(web(world.bob), reply(world).pk, draft_text="고친 답장")
    assert p.edited and p.payload["body"] == "고친 답장" and p.draft_text == "고친 답장"
    assert "고친 답장" in mails()[0].body


def test_reject_never_executes(world: World) -> None:
    p = queue.reject(web(world.bob), reply(world).pk, note="톤이 딱딱함")
    assert (p.status, p.decision_note) == ("rejected", "톤이 딱딱함")
    assert mails() == []
    with pytest.raises(queue.ProposalConflict):
        queue.approve(web(world.bob), p.pk)


def test_self_approval_refused_by_user_id_whatever_the_path(world: World) -> None:
    by_mcp = queue.propose(
        token(world.alice, "inquiry.reply"),
        "inquiry.reply",
        payload={"inquiry": world.inquiry.pk, "body": "x"},
        origin="mcp",
    )
    with pytest.raises(queue.SelfApproval):  # MCP 로 요청, 세션으로 결정
        queue.approve(web(world.alice), by_mcp.pk)
    with pytest.raises(queue.SelfApproval):
        queue.reject(web(world.alice), by_mcp.pk, note="")
    assert security("self_approval") == 2
    assert get_scoped(Proposal, by_mcp.pk).status == "pending"


def test_token_cannot_decide(world: World) -> None:
    p = reply(world)
    for via in ("api", "mcp"):
        with pytest.raises(queue.SessionRequired):
            queue.approve(token(world.bob, "inquiry.reply", "ai.approve", via=via), p.pk)
    assert security("session_required") >= 1
    assert get_scoped(Proposal, p.pk).status == "pending" and mails() == []


def test_decider_needs_approve_and_action_scope(world: World) -> None:
    viewer = member(world.tenant, "viewer", "viewer")
    with pytest.raises(InsufficientScope):
        queue.approve(web(viewer), reply(world).pk)
    assert mails() == []


def test_stale_version_conflicts(world: World) -> None:
    p = reply(world)
    queue.reject(web(world.bob), p.pk, note="x", version=p.version)
    with pytest.raises(queue.ProposalConflict):
        queue.approve(web(world.director), p.pk, version=p.version)


def test_expired_cannot_be_approved_and_sweep_marks_it(world: World) -> None:
    p = reply(world)
    world.clock.advance(73 * 3600)
    with pytest.raises(queue.ProposalConflict):
        queue.approve(web(world.bob), p.pk)
    assert queue.sweep()["expired"] == 1
    assert get_scoped(Proposal, p.pk).status == "expired" and mails() == []


# ── 실행 직전 재검사 ─────────────────────────────────────────────────────


def test_requester_scope_revoked_then_owner_approves_is_forbidden(world: World) -> None:
    p = reply(world)
    regrant(world.alice, "viewer")
    done = queue.approve(web(world.director), p.pk)
    assert (done.status, done.failure) == ("failed", "forbidden")
    assert mails() == [] and security("forbidden") == 1


def test_requester_disabled_is_not_executed(world: World) -> None:
    p = reply(world)
    Membership.objects.filter(pk=world.alice.pk).update(status=Membership.Status.DISABLED)
    done = queue.approve(web(world.bob), p.pk)
    assert (done.status, done.failure) == ("failed", "origin_inactive") and mails() == []


def test_delegation_cap_holds_even_if_role_grows(world: World) -> None:
    """요청 당시 토큰이 가진 스코프만 — 나중에 역할이 넓어져도 위임 상한은 그대로."""
    p = queue.propose(
        token(world.alice, "inquiry.reply"),
        "inquiry.reply",
        payload={"inquiry": world.inquiry.pk, "body": "x"},
        origin="mcp",
    )
    Proposal.objects.filter(pk=p.pk).update(requested_scopes=["booking.read"])  # 다른 상한
    regrant(world.alice, "admin")
    done = queue.approve(web(world.bob), p.pk)
    assert (done.status, done.failure) == ("failed", "forbidden") and mails() == []


def _approved_not_run(w: World) -> Proposal:
    """승인 커밋 직후 프로세스가 죽은 꼴 — approved 로 남는다."""
    p = reply(w)
    scoped_update(
        Proposal.objects.filter(pk=p.pk),
        status="approved",
        decided_by_user=str(w.bob.user_id),
        decision_kind="human",
    )
    return p


def test_approver_revoked_after_approval(world: World) -> None:
    p = _approved_not_run(world)
    regrant(world.bob, "viewer")
    done = queue.execute(p.pk)
    assert (done.status, done.failure) == ("failed", "approver_revoked") and mails() == []


def test_target_changed_after_proposal(world: World) -> None:
    p = reply(world)
    inquiry = get_scoped(Inquiry, world.inquiry.pk)
    inquiry.body = "보강 대신 환불해 주세요"
    inquiry.save()
    done = queue.approve(web(world.bob), p.pk)
    assert (done.status, done.failure) == ("failed", "target_changed") and mails() == []


def test_worker_runs_approved_left_behind(world: World) -> None:
    p = _approved_not_run(world)
    assert queue.sweep()["executed"] == 1
    assert get_scoped(Proposal, p.pk).status == "executed" and len(mails()) == 1


class _Killed(BaseException):
    """프로세스가 죽은 꼴(어떤 except 도 잡지 않는다)."""


def test_worker_killed_while_executing_sends_once(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = inquiries.answer
    calls: list[str] = []

    def dies_after_send(*args: object, **kwargs: object) -> Inquiry:
        result = real(*args, **kwargs)  # type: ignore[arg-type]
        calls.append("sent")
        if len(calls) == 1:
            raise _Killed
        return result

    monkeypatch.setattr(inquiries, "answer", dies_after_send)
    p = reply(world)
    with pytest.raises(_Killed):
        queue.approve(web(world.bob), p.pk)
    assert get_scoped(Proposal, p.pk).status == "executing"
    assert queue.sweep()["executed"] == 0  # 임대 중에는 아무도 다시 잡지 않는다
    world.clock.advance(301)
    assert queue.sweep()["executed"] == 1
    done = get_scoped(Proposal, p.pk)
    assert (done.status, done.attempts) == ("executed", 2)
    assert calls == ["sent", "sent"] and len(mails()) == 1  # 같은 멱등 키 → 메일 한 통


def test_late_executor_after_lease_does_not_write(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """E2(#81) — 실행이 임대를 넘기면 아무도 다시 잡지 않았어도 결과를 쓰지 않는다. 다시 잡은
    실행이 멱등 키로 효과 한 번에 끝낸다."""
    real = inquiries.answer
    calls: list[str] = []

    def slow(*args: object, **kwargs: object) -> Inquiry:
        result = real(*args, **kwargs)  # type: ignore[arg-type]
        calls.append("sent")
        if len(calls) == 1:
            world.clock.advance(queue.lease().total_seconds() + 1)
        return result

    monkeypatch.setattr(inquiries, "answer", slow)
    p = reply(world)
    queue.approve(web(world.bob), p.pk)
    late = get_scoped(Proposal, p.pk)
    assert (late.status, late.attempts) == ("executing", 1)
    assert queue.sweep()["executed"] == 1
    done = get_scoped(Proposal, p.pk)
    assert (done.status, done.attempts) == ("executed", 2)
    assert calls == ["sent", "sent"] and len(mails()) == 1


def test_late_executor_does_not_overwrite_new_owner(world: World) -> None:
    """E2(#81) — 늦은 실행자의 끝 쓰기는 다시 잡은 실행자의 임대를 덮지 않는다(주인 표지)."""
    p = _approved_not_run(world)
    late = queue._claim(p.pk)
    assert late is not None
    world.clock.advance(queue.lease().total_seconds() + 1)
    assert queue._claim(p.pk) is not None  # 다른 실행자가 다시 잡음

    queue._fail(late, "internal_error")

    now_row = get_scoped(Proposal, p.pk)
    assert (now_row.status, now_row.attempts, now_row.failure) == ("executing", 2, "")


def test_review_reclaim_skips_checks(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """첫 시도가 보내기 전에 죽고, 재시도 전에 승인자가 강등되면 재시도도 실행하지 않는다."""
    real = inquiries.answer
    calls: list[str] = []

    def dies_before_send(*args: object, **kwargs: object) -> Inquiry:
        calls.append("called")
        if len(calls) == 1:
            raise _Killed
        return real(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(inquiries, "answer", dies_before_send)
    p = reply(world)
    with pytest.raises(_Killed):
        queue.approve(web(world.bob), p.pk)
    regrant(world.bob, "viewer")
    world.clock.advance(301)
    queue.sweep()
    done = get_scoped(Proposal, p.pk)
    assert (done.status, done.failure, done.attempts) == ("failed", "approver_revoked", 2)
    assert calls == ["called"] and mails() == []
    assert security("approver_revoked") == 1


# ── 객체 규칙은 근원(요청자)의 신원으로 ────────────────────────────────────


def _memo(ctx: ActionContext, payload: Payload) -> JSON:
    booking = get_scoped(Booking, payload["booking"])
    booking.memo = str(payload["memo"])
    booking.save(update_fields=["memo"])
    return {"booking": booking.pk}


def _booking(payload: Payload) -> Booking:
    return get_scoped(Booking, payload["booking"])


@pytest.fixture
def memo_action() -> Iterator[None]:
    with actions.ACTIONS.override({}):
        actions.register(
            actions.Action("test.booking_memo", "booking.update", _memo, target=_booking)
        )
        yield


def test_object_rule_judged_on_requester(world: World, memo_action: None) -> None:
    for m in (world.alice, world.bob):  # 강사 일도 한다
        RoleAssignment.objects.create(membership=m, role=Role.objects.get(key="staff", tenant=None))
    course = Course.objects.create(name="수학", instructor=world.alice)
    student = Student.objects.create(name="이두리", phone="01000000002")
    booking = Booking.objects.create(course=course, student=student)
    p = queue.propose(
        web(world.alice), "test.booking_memo", payload={"booking": booking.pk, "memo": "m"}
    )
    with pytest.raises(InsufficientScope):  # 담당이 아닌 강사는 입구에서 막힌다
        queue.propose(
            web(world.bob), "test.booking_memo", payload={"booking": booking.pk, "memo": "m"}
        )
    Course.objects.filter(pk=course.pk).update(instructor=world.bob)  # 담당이 바뀌었다
    done = queue.approve(web(world.director), p.pk)
    assert (done.status, done.failure) == ("failed", "forbidden")
    assert get_scoped(Booking, booking.pk).memo == ""


def test_action_error_marks_failed(world: World) -> None:
    Student.objects.filter(pk=world.inquiry.student_id).update(email="")
    done = queue.approve(web(world.bob), reply(world).pk)
    assert (done.status, done.failure) == ("failed", "invalid_args")


# ── MCP 사람 승인 도구 ──────────────────────────────────────────────────


class _Args(BaseModel):
    inquiry: int
    body: str


def test_tool_registration_rules() -> None:
    from django.core.exceptions import ImproperlyConfigured

    def handler(ctx: ToolContext, args: _Args) -> None:
        return None

    with pytest.raises(ImproperlyConfigured):
        register(Tool("t_h", "d", "inquiry.reply", _Args, handler, approval="human"))
    with pytest.raises(ImproperlyConfigured):
        register(
            Tool(
                "t_h",
                "d",
                "inquiry.reply",
                _Args,
                handler,
                approval="human",
                action="inquiry.reply",
                confirm=True,
            )
        )


# ── 경합(실제 DB) ──────────────────────────────────────────────────────


def _race(world: World, *decisions: str) -> list[str]:
    with with_tenant(world.tenant):
        p = reply(world)
    gate = threading.Barrier(len(decisions))
    results: list[str] = []
    lock = threading.Lock()
    deciders = {"approve": world.bob, "approve2": world.director, "reject": world.director}

    def decide(kind: str) -> None:
        try:
            with with_tenant(world.tenant), use_clock(FixedClock(NOON)):
                gate.wait(5)
                try:
                    if kind == "reject":
                        queue.reject(web(deciders[kind]), p.pk, note="x", version=1)
                    else:
                        queue.approve(web(deciders[kind]), p.pk, version=1)
                    outcome = kind
                except KitError as error:
                    outcome = error.code
                with lock:
                    results.append(outcome)
        finally:
            connection.close()

    threads = [threading.Thread(target=decide, args=(k,)) for k in decisions]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
    return sorted(results)


@pytest.mark.skipif(connection.vendor == "sqlite", reason="동시 갱신은 PostgreSQL·MySQL")
@pytest.mark.django_db(transaction=True)
def test_concurrent_approvals_one_wins_and_runs_once() -> None:
    with use_clock(FixedClock(NOON)):
        tenant = Tenant.objects.create(slug="race", name="경합")
        w = _world(tenant)
        results = _race(w, "approve", "approve2")
        with with_tenant(tenant):
            assert len(mails()) == 1
            assert Proposal.objects.get().status == "executed"
    assert results == ["approve", "proposal_conflict"] or results == [
        "approve2",
        "proposal_conflict",
    ]


@pytest.mark.skipif(connection.vendor == "sqlite", reason="동시 갱신은 PostgreSQL·MySQL")
@pytest.mark.django_db(transaction=True)
def test_concurrent_approve_and_reject_one_wins() -> None:
    with use_clock(FixedClock(NOON)):
        tenant = Tenant.objects.create(slug="race2", name="경합")
        w = _world(tenant)
        results = _race(w, "approve", "reject")
        with with_tenant(tenant):
            status = Proposal.objects.get().status
            sent = len(mails())
    assert "proposal_conflict" in results and len(results) == 2
    assert (status, sent) in (("executed", 1), ("rejected", 0))


def _world(tenant: Tenant) -> World:
    director = member(tenant, f"director-{tenant.slug}", "admin")
    alice = member(tenant, f"alice-{tenant.slug}", "counselor")
    bob = member(tenant, f"bob-{tenant.slug}", "counselor")
    with with_tenant(tenant):
        install_templates()
        kim = Student.objects.create(name="김하나", phone="01000000001", email="kim@x.test")
        inquiry = Inquiry.objects.create(student=kim, subject="보강", body="보강 언제예요?")
    return World(tenant, director, alice, bob, inquiry, FixedClock(NOON))


# ── 대상 조회는 문맥 테넌트 안에서만(우회 매니저 없음) ───────────────────────


def test_target_lookup_stays_in_tenant(world: World) -> None:
    other = Tenant.objects.create(slug="other", name="다른")
    with with_tenant(other):
        foreign = Student.objects.create(name="남", phone="01000000009")
    mine = Student.objects.create(name="내", phone="01000000008")
    # TenantScoped: 남의 행은 없는 것과 같다
    assert actions.fetch_target(Student, foreign.pk) is None
    assert actions.version_of(foreign) == "gone"
    assert actions.fetch_target(Student, mine.pk) == mine
    # tenant FK 가 있는 비 TenantScoped: 남의 행은 없고, 전역 행(tenant=None)과 내 행은 보인다
    global_role = Role.objects.get(key="staff", tenant=None)
    foreign_role = Role.objects.create(key="x", name="x", tenant=other)
    own_role = Role.objects.create(key="y", name="y", tenant=world.tenant)
    assert actions.fetch_target(Role, foreign_role.pk) is None
    assert actions.fetch_target(Role, global_role.pk) == global_role
    assert actions.fetch_target(Role, own_role.pk) == own_role
    assert actions.version_of(foreign_role) == "gone"


def test_compat_vector_proposal_events(world: World) -> None:
    """호환 벡터 `core/events/ai.proposal.{created,decided,executed}.json`."""
    names = ("ai.proposal.created", "ai.proposal.decided", "ai.proposal.executed")
    with event_compat.recording(*names) as seen:
        p = reply(world)
    event_compat.check("proposed", seen, *names)
    with event_compat.recording(*names) as seen:
        queue.approve(web(world.bob), p.pk)
    event_compat.check("approved_and_executed", seen, *names)
    with event_compat.recording(*names) as seen:
        queue.reject(web(world.bob), reply(world).pk, note="x")
    event_compat.check("proposed_then_rejected", seen, *names)
