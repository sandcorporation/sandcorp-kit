"""자동화 규칙 시험(spec/modules/ai.md 「자동화 규칙」) — 저장·조건·걸림·처리·auto 경로·집계·HTTP.

시험 전용 동작 `test.rule_memo`(예약 메모, 객체 규칙 `OwnCourseOnly` 가 걸리는 `booking.update`)와
사람 승인 강제 동작 `test.rule_human` 을 쓴다. 제공자는 fake.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, cast

import pytest
from booking.models import Booking, Course, Student
from django.conf import settings
from django.db import transaction
from django.test import Client, override_settings

from sandcorp_kit.ai import actions, authored, queue, rules
from sandcorp_kit.ai.actions import ActionContext, Payload
from sandcorp_kit.ai.models import AiAuthored, AiRun, Proposal, Rule, RuleRun
from sandcorp_kit.ai.prompts import default_prompt
from sandcorp_kit.ai.providers import (
    JSON,
    FakeProvider,
    LlmRequest,
    LlmResponse,
    Usage,
)
from sandcorp_kit.ai.signals import rule_toggled
from sandcorp_kit.ai.slots import llm_provider
from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.auth.session import AUTH_AT
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import InsufficientScope, InvalidArgs, KitError
from sandcorp_kit.core.ext.testing import for_this_test, isolated, unsealed
from sandcorp_kit.core.models import Membership, Tenant
from sandcorp_kit.core.principal import SESSION_ISSUER, Principal
from sandcorp_kit.core.signals import kit_ops_alert
from sandcorp_kit.perm.effective import membership_scopes
from sandcorp_kit.perm.models import Role, RoleAssignment
from tests import event_compat
from tests.people import login, member
from tests.shared_rows import shared_fixture

NOON = datetime(2026, 3, 10, 3, 0, tzinfo=UTC)
HANBIT = {"X-Tenant": "hanbit"}
EVENT = "test.booking_event"

default_prompt("test.rule", template="예약 {{ booking }} 메모를 쓴다", params={"max_tokens": 50})

effects: list[str] = []


def _booking(payload: Payload) -> Booking:
    pk = payload["booking"]
    assert isinstance(pk, int)
    return Booking.objects.get(pk=pk)  # check_tenancy: allow — 시험 동작


@pytest.fixture(autouse=True)
def test_actions() -> Iterator[None]:
    def memo(ctx: ActionContext, payload: Payload) -> JSON:
        booking = _booking(payload)
        effects.append(ctx.execution_key)
        booking.memo = str(payload.get("memo", ""))
        booking.save(update_fields=["memo"])
        authored.mark(booking, "memo", ai_run=ctx.proposal.ai_run, proposal=ctx.proposal)
        return {"memo": booking.memo}

    for_this_test(actions.ACTIONS.override({}))
    actions.register(
        actions.Action(
            "test.rule_memo", "booking.update", memo, target=_booking, draft_field="memo"
        )
    )
    actions.register(
        actions.Action(
            "test.rule_human",
            "booking.update",
            memo,
            target=_booking,
            approval="human",
            draft_field="memo",
        )
    )
    effects.clear()
    yield


@dataclass
class World:
    tenant: Tenant
    director: Membership
    deputy: Membership  # 다른 원장 — 승인자
    teacher: Membership
    booking: Booking
    clock: FixedClock
    fake: FakeProvider


def _build_world() -> World:
    """DB 행을 모듈에서 한 번 만든다(`shared_rows.py`) — 시계·AI 제공자·테넌트는 시험마다 건다."""
    clock = FixedClock(NOON)
    fake = FakeProvider()
    with use_clock(clock), llm_provider.override({"fake": fake}):
        tenant = Tenant.objects.create(slug="hanbit", name="한빛")
        director = member(tenant, "director", "admin")
        deputy = member(tenant, "deputy", "admin")
        teacher = member(tenant, "teacher", "staff")
        with with_tenant(tenant):
            course = Course.objects.create(name="수학")
            kim = Student.objects.create(name="김하나", phone="01000000001")
            booking = Booking.objects.create(course=course, student=kim)
            return World(tenant, director, deputy, teacher, booking, clock, fake)


@contextmanager
def _enter_world(world: World) -> Iterator[World]:
    world.clock, world.fake = FixedClock(NOON), FakeProvider()
    with (
        use_clock(world.clock),
        llm_provider.override({"fake": world.fake}),
        with_tenant(world.tenant),
    ):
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


def token(m: Membership) -> Principal:
    return Principal(
        iss="https://auth.test",
        sub=f"u{m.user_id}",
        kind="user",
        via="api",
        user_id=str(m.user_id),
        client_id="cli",
        tenant_id=m.tenant_id,
        membership_id=m.pk,
        scopes=membership_scopes(m.pk),
    )


def make_rule(
    w: World, *, mode: str = "auto", action: str = "test.rule_memo", **more: object
) -> Rule:
    return rules.save_rule(
        web(w.director),
        name=f"규칙 {action} {mode}",
        trigger=EVENT,
        purpose="classify.booking",
        prompt_key="test.rule",
        action_key=action,
        mode=mode,
        scopes=more.pop("scopes", ["booking.update", "booking.update_any"]),  # type: ignore[arg-type]
        condition=more.pop("condition", []),
    )


def fire(w: World, **fields: JSON) -> list[RuleRun]:
    return rules.fire(EVENT, fields={"booking": w.booking.pk, **fields})


def answer(memo: str) -> LlmResponse:
    return LlmResponse(memo, Usage(input=10, output=5), "demo-small", json={"memo": memo})


def security(reason: str) -> int:
    return AuditEvent.objects.filter(kind="security", meta__reason=reason).count()


# ── 저장 ──────────────────────────────────────────────────────────────


def test_rule_scope_wider_than_owner_is_refused(world: World) -> None:
    with pytest.raises(KitError) as caught:
        rules.save_rule(
            web(world.teacher),
            name="넓은 규칙",
            trigger=EVENT,
            purpose="classify.booking",
            action_key="test.rule_memo",
            scopes=["booking.update"],
        )
    assert caught.value.code == "insufficient_scope"  # ai.manage 없음
    with pytest.raises(KitError) as wide:
        rules.save_rule(
            _narrow(world.director, "ai.manage", "booking.update"),
            name="넓은 규칙",
            trigger=EVENT,
            purpose="classify.booking",
            action_key="test.rule_memo",
            scopes=["booking.*"],
        )
    assert wide.value.code == "rule_scope_exceeds_owner"
    assert security("rule_scope_exceeds_owner") == 1
    assert Rule.objects.count() == 0


def _narrow(m: Membership, *scopes: str) -> Principal:
    p = web(m)
    return Principal(
        iss=p.iss,
        sub=p.sub,
        kind=p.kind,
        via=p.via,
        user_id=p.user_id,
        tenant_id=p.tenant_id,
        membership_id=p.membership_id,
        scopes=frozenset(scopes),
    )


def test_rule_scopes_must_cover_action_and_condition_must_be_valid(world: World) -> None:
    with pytest.raises(InvalidArgs) as uncovered:
        make_rule(world, scopes=["booking.read"])
    assert uncovered.value.fields == {"scopes": ["action"]}
    with pytest.raises(InvalidArgs):
        make_rule(world, condition=[{"field": "x", "op": "regex", "value": "."}])
    with pytest.raises(InvalidArgs):
        make_rule(world, condition={"field": "x"})


def test_auto_rule_needs_web_session(world: World) -> None:
    with pytest.raises(KitError) as caught:
        rules.save_rule(
            token(world.director),
            name="토큰 auto",
            trigger=EVENT,
            purpose="classify.booking",
            action_key="test.rule_memo",
            mode="auto",
            scopes=["booking.update"],
        )
    assert caught.value.code == "session_required"
    rule = make_rule(world, mode="approve")
    with pytest.raises(KitError) as toggled:
        rules.set_rule(token(world.director), rule.pk, mode="auto")
    assert toggled.value.code == "session_required"
    assert rules.set_rule(token(world.director), rule.pk, enabled=False).enabled is False


# ── 조건·걸림 ──────────────────────────────────────────────────────────


def test_condition_operators() -> None:
    fields: dict[str, JSON] = {"status": "requested", "count": 3, "tags": ["a"], "name": "김하나"}
    ok: list[dict[str, JSON]] = [
        {"field": "status", "op": "eq", "value": "requested"},
        {"field": "count", "op": "gte", "value": 3},
        {"field": "count", "op": "lt", "value": 4.5},
        {"field": "status", "op": "in", "value": ["requested", "confirmed"]},
        {"field": "tags", "op": "contains", "value": "a"},
        {"field": "name", "op": "contains", "value": "하나"},
        {"field": "missing", "op": "exists", "value": False},
    ]
    assert rules.matches(ok, fields)
    assert not rules.matches([{"field": "count", "op": "gt", "value": "3"}], fields)  # 섞인 종류
    assert not rules.matches([{"field": "status", "op": "ne", "value": "requested"}], fields)

    for_this_test(rules.OPERATORS.override({}))

    @rules.operator("test.startswith")
    def startswith(left: JSON, right: JSON) -> bool:
        return isinstance(left, str) and isinstance(right, str) and left.startswith(right)

    assert rules.matches([{"field": "name", "op": "test.startswith", "value": "김"}], fields)
    with pytest.raises(ValueError):
        rules.operator("test.startswith")(lambda left, right: True)


def test_fire_matches_condition_dedupes_and_rolls_back_with_business(world: World) -> None:
    make_rule(world, condition=[{"field": "status", "op": "eq", "value": "requested"}])
    assert fire(world, status="confirmed") == []
    assert len(rules.fire(EVENT, fields={"booking": 1, "status": "requested"}, dedupe="d1")) == 1
    assert rules.fire(EVENT, fields={"booking": 1, "status": "requested"}, dedupe="d1") == []
    with pytest.raises(RuntimeError), transaction.atomic():
        fire(world, status="requested")
        raise RuntimeError("업무 롤백")
    assert RuleRun.objects.count() == 1


def test_disabled_rule_does_not_fire_and_pending_run_is_skipped(world: World) -> None:
    rule = make_rule(world)
    [run] = fire(world)
    rules.set_rule(web(world.director), rule.pk, enabled=False)
    assert fire(world) == []
    assert rules.process(run.pk).status == "skipped"  # type: ignore[union-attr]
    assert Proposal.objects.count() == 0 and effects == []


# ── auto 경로 ──────────────────────────────────────────────────────────


def test_auto_rule_executes_once_without_human_and_audits_auto(world: World) -> None:
    rule = make_rule(world)
    world.fake.script(answer("체험 수업"))
    [run] = fire(world)
    assert rules.process_due() == {"processed": 1}
    run.refresh_from_db()
    proposal = Proposal.objects.get()
    assert (run.status, run.proposal_id, run.ai_run_id) == ("done", proposal.pk, proposal.ai_run_id)
    assert (proposal.status, proposal.decision_kind, proposal.decided_by_user) == (
        "executed",
        "auto",
        "",
    )
    assert (proposal.origin, proposal.rule_id, proposal.rule_owner_user) == (
        "rule",
        rule.pk,
        str(world.director.user_id),
    )
    world.booking.refresh_from_db()
    assert world.booking.memo == "체험 수업" and effects == [proposal.pk]
    approved = AuditEvent.objects.get(action="proposal.approved", target_id=proposal.pk)
    assert approved.meta["decided_by"] == f"auto(rule={rule.pk})"
    changed = AuditEvent.objects.get(action="booking.updated", target_id=str(world.booking.pk))
    assert changed.meta["approved_by"] == f"auto(rule={rule.pk})" and changed.meta["ai_draft"]
    assert changed.actor_kind == "ai"
    assert authored.badges(world.booking) == {
        "memo": {"ai_run": proposal.ai_run_id, "proposal": proposal.pk, "edited": False}
    }
    # 다시 돌아도 걸림·실행은 그대로
    assert rules.process_due() == {"processed": 0} and queue.sweep()["executed"] == 0


@pytest.mark.parametrize("change", [{"enabled": False}, {"mode": "approve"}])
def test_auto_revoked_when_rule_changes_before_execution(
    world: World, change: dict[str, object]
) -> None:
    rule = make_rule(world)
    origin = queue.rule_origin(rule)
    assert origin is not None
    proposal = queue.propose_rule(rule, origin, payload={"booking": world.booking.pk, "memo": "x"})
    assert (proposal.status, proposal.decision_kind) == ("approved", "auto")
    rules.set_rule(web(world.director), rule.pk, **change)  # type: ignore[arg-type]
    done = queue.execute(proposal.pk)
    assert (done.status, done.failure) == ("failed", "auto_revoked")
    assert effects == []


def test_human_approval_action_stays_pending_under_auto_rule(world: World) -> None:
    make_rule(world, action="test.rule_human")
    fire(world)
    rules.process_due()
    proposal = Proposal.objects.get()
    assert (proposal.status, proposal.decision_kind) == ("pending", "")
    assert queue.sweep()["executed"] == 0 and effects == []
    with pytest.raises(KitError) as own:
        queue.approve(web(world.director), proposal.pk)
    assert own.value.code == "self_approval"
    done = queue.approve(web(world.deputy), proposal.pk, draft_text="고친 메모")
    assert (done.status, done.decision_kind, done.edited) == ("executed", "human", True)
    world.booking.refresh_from_db()
    assert world.booking.memo == "고친 메모" and len(effects) == 1


def test_approve_rule_waits_and_manual_proposals_are_never_auto(world: World) -> None:
    make_rule(world, mode="approve")
    fire(world)
    rules.process_due()
    assert Proposal.objects.get().status == "pending" and effects == []
    manual = queue.propose(
        web(world.director), "test.rule_memo", payload={"booking": world.booking.pk, "memo": "m"}
    )
    assert (manual.status, manual.decision_kind) == ("pending", "")


# ── 근원 권한 ──────────────────────────────────────────────────────────


def test_owner_losing_scope_fails_execution_as_forbidden(world: World) -> None:
    rule = make_rule(world)
    origin = queue.rule_origin(rule)
    assert origin is not None
    proposal = queue.propose_rule(rule, origin, payload={"booking": world.booking.pk, "memo": "x"})
    RoleAssignment.objects.filter(membership=world.director).delete()
    RoleAssignment.objects.create(
        membership=world.director, role=Role.objects.get(key="viewer", tenant=None)
    )
    done = queue.execute(proposal.pk)
    assert (done.status, done.failure) == ("failed", "forbidden") and effects == []


def test_rule_scopes_cap_owner_object_rule(world: World) -> None:
    """규칙 스코프에 `booking.update_any` 가 없으면 원장도 담당 강사 규칙에 걸린다."""
    make_rule(world, scopes=["booking.update"])
    fire(world)
    rules.process_due()
    run = RuleRun.objects.get()
    assert (run.status, run.failure) == ("failed", "insufficient_scope")
    assert Proposal.objects.count() == 0


def test_inactive_owner_and_budget_and_prompt_failures(world: World) -> None:
    make_rule(world)
    [budget_run] = fire(world)
    kit = settings.SANDCORP_KIT
    usage = {
        **cast(dict[str, object], kit["USAGE"]),
        "RULES": [{"key": "ai.monthly.cost", "limit": 0}],
    }
    with override_settings(SANDCORP_KIT={**kit, "USAGE": usage}):
        assert rules.process(budget_run.pk).failure == "ai_budget_exceeded"  # type: ignore[union-attr]
    [missing] = rules.fire(EVENT, fields={"status": "x"})
    assert rules.process(missing.pk).failure == "prompt_variable_missing"  # type: ignore[union-attr]
    Membership.objects.filter(pk=world.director.pk).update(status=Membership.Status.DISABLED)
    [inactive] = fire(world)
    assert rules.process(inactive.pk).failure == "origin_inactive"  # type: ignore[union-attr]
    assert Proposal.objects.count() == 0


# ── 임대·재처리 ────────────────────────────────────────────────────────


def test_run_left_running_is_retaken_after_lease(world: World) -> None:
    make_rule(world, mode="approve")
    [run] = fire(world)
    assert rules._claim(run.pk) is not None  # 이 워커가 죽었다
    assert rules.process_due() == {"processed": 0}
    world.clock.advance(rules.LEASE.total_seconds() + 1)
    assert rules.process_due() == {"processed": 1}
    assert Proposal.objects.count() == 1


def test_slow_worker_losing_lease_does_not_duplicate_proposal(world: World) -> None:
    """A 가 AI 를 기다리는 사이 임대가 끝나 B 가 같은 걸림을 끝내면 A 의 제안은 되돌린다."""
    make_rule(world, mode="approve")
    [run] = fire(world)

    def slow(request: LlmRequest) -> LlmResponse:
        world.clock.advance(rules.LEASE.total_seconds() + 1)
        assert rules.process(run.pk) is not None  # B
        return answer("A 의 메모")

    world.fake.script(slow, answer("B 의 메모"))
    assert rules.process(run.pk) is None  # A
    run.refresh_from_db()
    proposal = Proposal.objects.get()
    assert (run.status, run.proposal_id, proposal.draft_text) == ("done", proposal.pk, "B 의 메모")


def test_slow_worker_past_lease_does_not_close_even_if_nobody_retook(world: World) -> None:
    """E2(#81) — AI 를 기다리는 사이 임대가 끝났으면 아무도 다시 잡지 않았어도 닫지 않는다.
    제안은 되돌리고, 다시 잡은 처리가 한 번 만든다."""
    make_rule(world, mode="approve")
    [run] = fire(world)

    def slow(request: LlmRequest) -> LlmResponse:
        world.clock.advance(rules.LEASE.total_seconds() + 1)
        return answer("늦은 메모")

    world.fake.script(slow, answer("다시 잡은 메모"))
    assert rules.process(run.pk) is None
    run.refresh_from_db()
    assert (run.status, Proposal.objects.count()) == ("running", 0)
    assert rules.process_due() == {"processed": 1}
    run.refresh_from_db()
    proposal = Proposal.objects.get()
    assert (run.status, proposal.draft_text) == ("done", "다시 잡은 메모")


# ── 집계·신호·HTTP ────────────────────────────────────────────────────


def fresh(m: Membership) -> Client:
    client = login(m)
    session = client.session
    session[AUTH_AT] = NOON.timestamp()
    session.save()
    return client


def test_rules_http_stats_toggle_runs_and_connections(world: World) -> None:
    auto = make_rule(world)
    make_rule(world, mode="approve", action="test.rule_human")
    fire(world)
    rules.process_due()
    seen: list[tuple[int, str]] = []
    rule_toggled.connect(lambda sender, rule, by, **_: seen.append((rule.pk, by)), weak=False)
    director = fresh(world.director)
    try:
        listed = director.get("/kit/ai/rules", headers=HANBIT).json()["data"]
        stats = {
            r["id"]: (r["runs_7d"], r["auto_7d"], r["pending"], r["failed_7d"]) for r in listed
        }
        assert stats[auto.pk] == (1, 1, 0, 0)
        assert sorted(stats.values()) == [(1, 0, 1, 0), (1, 1, 0, 0)]
        patched = director.patch(
            f"/kit/ai/rules/{auto.pk}",
            {"enabled": False, "version": auto.version},
            content_type="application/json",
            headers=HANBIT,
        )
        assert patched.status_code == 200 and patched.json()["enabled"] is False
        stale = director.patch(
            f"/kit/ai/rules/{auto.pk}",
            {"enabled": True, "version": auto.version},
            content_type="application/json",
            headers=HANBIT,
        )
        assert (stale.status_code, stale.json()["error"]) == (409, "proposal_conflict")
    finally:
        rule_toggled.receivers.clear()
    assert seen == [(auto.pk, str(world.director.user_id))]
    runs = director.get(f"/kit/ai/rules/{auto.pk}/runs", headers=HANBIT).json()["data"]
    assert [r["status"] for r in runs] == ["done"]
    teacher = fresh(world.teacher)
    denied = teacher.patch(
        f"/kit/ai/rules/{auto.pk}",
        {"enabled": True},
        content_type="application/json",
        headers=HANBIT,
    )
    assert denied.status_code == 403
    connections = director.get("/kit/ai/connections", headers=HANBIT).json()["data"]
    kinds = {(c["kind"], c["name"]) for c in connections}
    assert ("notify", "email") in kinds and ("ai", "fake") in kinds
    assert "secret" not in str(connections).lower()


def test_rule_patch_asks_recent_auth_only_for_auto_after_body_checks(world: World) -> None:
    """조건부 연산(#302): 모르는 키·타입 → `mode=auto` 면 최근 인증 → `version` 타입."""
    rule = make_rule(world, mode="auto")
    stale, recent = login(world.director), fresh(world.director)

    def patch(client: Client, body: object) -> tuple[int, str, list[str]]:
        got = client.patch(
            f"/kit/ai/rules/{rule.pk}", body, content_type="application/json", headers=HANBIT
        )
        data = got.json()
        return got.status_code, data.get("error", ""), sorted(data.get("fields", []))

    assert patch(stale, {"mode": "approve"}) == (200, "", [])
    assert patch(stale, {"mode": "auto"}) == (401, "reauth_required", [])
    assert patch(stale, {"mode": "auto", "enabled": "no"}) == (400, "invalid_args", ["enabled"])
    assert patch(stale, {"mode": "auto", "nope": 1}) == (400, "invalid_args", ["nope"])
    assert patch(stale, {"mode": 3}) == (400, "invalid_args", ["mode"])
    assert patch(stale, {"mode": "auto", "version": "1"}) == (401, "reauth_required", [])
    assert patch(recent, {"mode": "auto", "version": "1"}) == (400, "invalid_args", ["version"])
    assert patch(recent, {"mode": "auto", "version": True}) == (400, "invalid_args", ["version"])
    # 결정은 본문보다 최근 인증이 먼저다.
    for action in ("approve", "reject"):
        got = stale.post(
            f"/kit/ai/proposals/x/{action}",
            "[1]",
            content_type="application/json",
            headers=HANBIT,
        )
        assert (got.status_code, got.json()["error"]) == (401, "reauth_required")


def test_ai_authored_touched_marks_edited(world: World) -> None:
    authored.mark(world.booking, "memo", ai_run=None)
    authored.touched(world.booking, "memo")
    assert authored.badges(world.booking)["memo"]["edited"] is True
    with pytest.raises(ValueError):
        authored.mark(world.booking, "nope", ai_run=None)
    assert AiAuthored.objects.count() == 1


def test_bearer_cannot_decide_rule_proposal(world: World) -> None:
    make_rule(world, mode="approve")
    fire(world)
    rules.process_due()
    proposal = Proposal.objects.get()
    with pytest.raises(KitError) as caught:
        queue.approve(token(world.deputy), proposal.pk)
    assert caught.value.code == "session_required"
    with pytest.raises(InsufficientScope):
        queue.approve(web(world.teacher), proposal.pk)


# ── 리뷰 재현 ─────────────────────────────────────────────────────────


def test_review_manage_only_flips_owner_rule_to_auto(world: World) -> None:
    """`ai.manage` 만 가진 사람이 남의 approve 규칙을 auto 로 바꿀 수 없다."""
    rule = make_rule(world, mode="approve")
    with pytest.raises(KitError) as caught:
        rules.set_rule(_narrow(world.deputy, "ai.manage"), rule.pk, mode="auto")
    assert caught.value.code == "rule_scope_exceeds_owner"
    assert Rule.objects.get(pk=rule.pk).mode == "approve"
    assert security("rule_scope_exceeds_owner") == 1
    # 끄기·approve 로 내리기는 권한을 줄이므로 ai.manage 로 된다
    lowered = rules.set_rule(_narrow(world.deputy, "ai.manage"), rule.pk, enabled=False)
    assert lowered.enabled is False


def test_set_rule_rechecks_owner_scope_when_raising(world: World) -> None:
    """owner 가 규칙 스코프를 잃은 뒤에는 auto 로 올리거나 다시 켜지 못한다."""
    rule = make_rule(world, mode="approve")
    rules.set_rule(web(world.director), rule.pk, enabled=False)
    RoleAssignment.objects.filter(membership=world.director).delete()
    RoleAssignment.objects.create(
        membership=world.director, role=Role.objects.get(key="viewer", tenant=None)
    )
    with pytest.raises(KitError) as raised:
        rules.set_rule(web(world.deputy), rule.pk, mode="auto")
    assert raised.value.code == "rule_scope_exceeds_owner"
    with pytest.raises(KitError) as enabled:
        rules.set_rule(web(world.deputy), rule.pk, enabled=True)
    assert enabled.value.code == "rule_scope_exceeds_owner"
    assert Rule.objects.filter(pk=rule.pk, enabled=False, mode="approve").exists()


def test_set_rule_by_full_scoped_manager_still_works(world: World) -> None:
    rule = make_rule(world, mode="approve")
    assert rules.set_rule(web(world.deputy), rule.pk, mode="auto").mode == "auto"


def test_rule_chain_stops_at_max_depth(world: World) -> None:
    """규칙 동작이 같은 이벤트를 다시 쏘는 고리 — 상한(기본 3)을 넘는 걸림은 실행 없이 남긴다."""

    def chain(ctx: ActionContext, payload: Payload) -> JSON:
        effects.append(ctx.execution_key)
        rules.fire(EVENT, fields={"booking": payload["booking"]})
        return {}

    actions.register(actions.Action("test.rule_chain", "booking.update", chain, target=_booking))
    make_rule(world, action="test.rule_chain")
    world.fake.script(*[answer("x") for _ in range(5)])
    fire(world)
    for _ in range(8):
        rules.process_due()
        queue.sweep()
    assert len(effects) == 4  # 깊이 0·1·2·3
    stopped = RuleRun.objects.get(failure="chain_too_deep")
    assert (stopped.status, stopped.depth) == ("skipped", 4)
    assert sorted(RuleRun.objects.values_list("depth", flat=True)) == [0, 1, 2, 3, 4]


def test_compat_vector_rule_toggled_and_auto_proposal(world: World) -> None:
    """호환 벡터 `ai.rule.toggled`·auto 규칙 제안의 `created` → `decided` 연속(같은 트랜잭션)."""
    names = ("ai.proposal.created", "ai.proposal.decided", "ai.rule.toggled")
    rule = make_rule(world)
    with event_compat.recording(*names) as seen:
        origin = queue.rule_origin(rule)
        assert origin is not None
        queue.propose_rule(rule, origin, payload={"booking": world.booking.pk})
    pair = ["ai.proposal.created", "ai.proposal.decided"]
    assert [s["event"] for s in seen if "envelope" not in s] == pair  # 동기 신호 차례
    assert event_compat.order(seen) == pair  # 구독 Outbox 행도 같은 차례
    event_compat.check("auto_rule", seen, "ai.proposal.created", "ai.proposal.decided")
    with event_compat.recording(*names) as seen:
        rules.set_rule(web(world.director), rule.pk, enabled=False)
    event_compat.check("disabled", seen, "ai.rule.toggled")


# ── 워커 입구(M0.1 입구 표 — `ai.provider` 정책·구조 규칙, X02) ─────────────


def _kit() -> dict[str, Any]:  # Any: 설정
    return dict(cast(dict[str, Any], settings.SANDCORP_KIT))  # Any: 설정


def _worker_kit(rule: str) -> dict[str, Any]:  # Any: 설정
    kit = _kit()
    if rule == "fake_not_allowed":  # 경로는 fake 그대로
        return {**kit, "TESTING": False, "ALLOW_FAKE": False, "DEMO_MODE": False}
    ai = dict(kit["AI"])
    ai["ROUTES"] = {**ai["ROUTES"], "classify.booking": ["anthropic:demo-small"]}
    kit["AI"] = ai
    kit["USAGE"] = {
        **kit["USAGE"],
        "PRICES": {**kit["USAGE"]["PRICES"], "anthropic:demo-small": {"input": 3, "output": 15}},
    }
    if rule == "demo_remote":
        kit["DEMO_MODE"] = True
    else:  # unknown_adapter — 구조 규칙
        kit["SLOTS"] = {**kit.get("SLOTS", {}), "ai.provider": {"anthropic": "pigeon"}}
    return kit


@pytest.mark.parametrize("rule", ["demo_remote", "fake_not_allowed", "unknown_adapter"])
def test_worker_refuses_misconfigured_provider(world: World, rule: str) -> None:
    """워커 `ai.rules` 도 같은 규칙으로 막힌다 — 걸림은 FAILED "misconfigured", 경보 하나,
    AiRun·제안 0, 원격 제공자는 만들지도 않는다(check 를 건너뛴 기동)."""
    seen: list[str] = []

    def receiver(sender: object, boundary: str, **_: object) -> None:
        seen.append(boundary)

    make_rule(world)
    [run] = fire(world)
    kit_ops_alert.connect(receiver, weak=False, dispatch_uid="ai-rules-worker")
    try:
        with override_settings(SANDCORP_KIT=_worker_kit(rule)):
            assert rules.process_due() == {"processed": 1}
    finally:
        kit_ops_alert.disconnect(dispatch_uid="ai-rules-worker")
    run.refresh_from_db()
    assert (run.status, run.failure) == ("failed", "misconfigured")
    assert seen == ["worker ai.rules"]
    assert AiRun.objects.count() == 0 and Proposal.objects.count() == 0
    assert world.fake.requests == [] and effects == []


class Mimic(FakeProvider):
    """고객 fake 어댑터 — 이름이 Fake 로 시작하지 않는다. 연결 응답은 `Adapter.fake` 로 본다."""

    name = "mimic"
    made = 0

    def __init__(self, *args: object, **kwargs: object) -> None:
        Mimic.made += 1
        super().__init__(*args, **kwargs)  # type: ignore[arg-type]


def test_connections_shows_customer_fake_adapter_without_making_it(world: World) -> None:
    """`GET /kit/ai/connections` 는 바인딩만 읽는다 — 고객 fake 도 fake 로, 생성·health 0."""
    kit = _kit()
    kit["AI"] = {**kit["AI"], "ROUTES": {"classify.booking": ["mine:m"]}}
    kit["SLOTS"] = {**kit.get("SLOTS", {}), "ai.provider": {"mine": "mimic"}}
    director = login(world.director)
    Mimic.made = 0
    with isolated():
        with unsealed():
            llm_provider.adapter("mimic", f"{__name__}.Mimic")
        with override_settings(SANDCORP_KIT=kit):
            data = director.get("/kit/ai/connections", headers=HANBIT).json()["data"]
    [mine] = [c for c in data if c["kind"] == "ai"]
    assert (mine["name"], mine["status"]) == ("mine", "fake")
    assert Mimic.made == 0
