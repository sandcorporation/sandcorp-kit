"""승인 큐(spec/modules/ai.md 「승인 큐」) — 제안 → 사람 결정 → 실행.

    p = queue.propose(principal, "inquiry.reply", payload={...}, draft_text=run_text, ai_run=run)
    queue.approve(session_principal, p.pk, draft_text="고친 문장")   # 결정 뒤 바로 실행한다
    queue.reject(session_principal, p.pk, note="…")

규칙:
- 제안 입구에서 요청자가 그 동작을 그 대상에 할 수 있어야 한다(아니면 거부·제안 0).
- 결정은 웹 세션 주체만(`session_required`), 요청자·규칙 owner 와 같은 `user_id` 는 거부
  (`self_approval`). 결정자도 그때 그 동작을 할 수 있어야 하고 스코프 `ai.approve` 가 있어야 한다.
- 상태는 조건부 갱신만 — 영향 0 이면 409 `proposal_conflict`(동시 승인·승인/반려 경합).
- 실행 직전 다시 검사(모든 시도): 근원(요청자: 요청 당시 상한 ∩ 지금 역할, 규칙: 규칙 스코프 ∩
  owner 지금 역할)·승인자의 지금 권한(auto 는 「자동 자격 재확인」)·대상 존재. 대상 판 비교만 첫
  시도에 한한다(재시도의 다른 판은 첫 시도 효과일 수 있다). 재시도는 같은 `execution_key` 로 부른다.
- 규칙발 제안(`propose_rule`)은 규칙 mode=auto 이고 동작이 `approval="human"` 이 아닐 때만
  approved·decision_kind=auto 로 태어난다. 그 밖은 언제나 pending.
"""

from __future__ import annotations

import logging
from contextvars import ContextVar
from datetime import timedelta

from django.apps import apps
from django.db import models, transaction
from django.db.models import F, Q
from django.dispatch import Signal

from sandcorp_kit.ai import actions
from sandcorp_kit.ai.actions import ActionContext, Payload
from sandcorp_kit.ai.budget import ai_settings
from sandcorp_kit.ai.models import LEASE_FIELD, AiRun, Proposal, Rule, RuleRun
from sandcorp_kit.ai.signals import proposal_created, proposal_decided, proposal_executed
from sandcorp_kit.audit.context import audit_context
from sandcorp_kit.audit.record import JSONValue, record_change
from sandcorp_kit.audit.security import record_security, refuse
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import current_tenant
from sandcorp_kit.core.errors import Conflict, InvalidArgs, KitError, NotFound, NotPermitted
from sandcorp_kit.core.events import emit
from sandcorp_kit.core.lease import expired as lease_expired
from sandcorp_kit.core.lease import held as lease_held
from sandcorp_kit.core.lease import take_over as lease_take_over
from sandcorp_kit.core.models import Membership
from sandcorp_kit.core.principal import SESSION_ISSUER, Principal
from sandcorp_kit.core.scoped import get_scoped, scoped_update
from sandcorp_kit.core.scopes import intersect, normalize
from sandcorp_kit.perm.check import check, require
from sandcorp_kit.perm.effective import membership_scopes

log = logging.getLogger(__name__)

# 제안을 보고 결정하는 스코프. 결정자는 이것과 동작 스코프가 둘 다 있어야 한다.
DECIDE_SCOPE = "ai.approve"
DECIDE_ACTION = "ai.proposal.decide"
EXECUTOR_ISSUER = "kit:ai"


class ProposalConflict(Conflict):
    code = "proposal_conflict"
    status = 409


class SelfApproval(NotPermitted):
    code = "self_approval"
    status = 403
    security = True


class SessionRequired(NotPermitted):
    code = "session_required"
    status = 403
    security = True


def _int_setting(name: str, default: int) -> int:
    value = ai_settings().get(name, default)
    return value if isinstance(value, int) and not isinstance(value, bool) else default


# 지금 실행 중인 규칙 동작이 쏘는 이벤트의 연쇄 깊이(규칙 밖이면 0). `rules.fire` 가 읽는다.
chain_depth: ContextVar[int] = ContextVar("kit_ai_rule_chain_depth", default=0)


def max_chain_depth() -> int:
    """규칙 연쇄 깊이 상한(`AI.RULE_MAX_DEPTH`, 기본 3). 넘는 걸림은 실행하지 않고 기록만."""
    return _int_setting("RULE_MAX_DEPTH", 3)


def ttl() -> timedelta:
    return timedelta(hours=_int_setting("PROPOSAL_TTL_HOURS", 72))


def lease() -> timedelta:
    return timedelta(seconds=_int_setting("EXECUTE_LEASE_SECONDS", 300))


def _label(model: type[models.Model]) -> str:
    return model._meta.label_lower


def _via(principal: Principal) -> str:
    if principal.via == "web":
        return Proposal.Via.WEB
    if principal.via == "mcp":
        return Proposal.Via.MCP
    return Proposal.Via.API


def _changed(proposal: Proposal, action: str, before: str, after: str, **more: JSONValue) -> None:
    changes: dict[str, tuple[JSONValue, JSONValue]] = {"status": (before, after)}
    record_change(
        action,
        target_type="proposal",
        target_id=proposal.pk,
        changes=changes,
        meta={"action_key": proposal.action_key, **more},
    )


# ── 제안 ──────────────────────────────────────────────────────────────────


def _nul_path(value: object, path: str = "payload") -> str | None:
    """NUL 이 든 첫 자리의 경로(`payload.body`·`payload.extra.0`). 없으면 None."""
    if isinstance(value, str):
        return path if "\x00" in value else None
    if isinstance(value, dict):
        for key, item in value.items():
            if isinstance(key, str) and "\x00" in key:
                return f"{path}.{key.replace(chr(0), '')}"
            if (found := _nul_path(item, f"{path}.{key}")) is not None:
                return found
    elif isinstance(value, (list, tuple)):
        for index, item in enumerate(value):
            if (found := _nul_path(item, f"{path}.{index}")) is not None:
                return found
    return None


def _require_storable(
    payload: Payload | None = None,
    *,
    draft_text: str | None = None,
    reason: str = "",
    note: str = "",
) -> None:
    """제안 저장소(`payload`·`draft_text`·`reason`·`decision_note`)에 쓰기 전 NUL 을 거부한다.

    제안은 승인 뒤 그대로 실행되는 인자라 NUL 을 다른 글자로 바꿔 두지 않는다 — PostgreSQL 의
    `text`·`jsonb` 는 NUL 을 저장하지 못한다(`DataError`·HTTP 500)(#141).
    **권한 검사 뒤**에 부른다 —
    권한 없는 요청이 `invalid_args` 로 가려져 거부 보안 기록을 잃지 않게."""
    found = None if payload is None else _nul_path(payload)
    for name, text in (("draft_text", draft_text), ("reason", reason), ("note", note)):
        if found is None and text is not None and "\x00" in text:
            found = name
    if found is not None:
        raise InvalidArgs("제안에 담을 수 없는 문자(NUL)가 있다", fields={found: ["nul"]})


def propose(
    principal: Principal,
    action_key: str,
    *,
    payload: Payload,
    origin: str = Proposal.Origin.MANUAL,
    draft_text: str | None = None,
    reason: str = "",
    ai_run: AiRun | None = None,
) -> Proposal:
    """사람(또는 그 위임 토큰)이 요청한 제안. 언제나 `pending`(사람 승인 없이 실행하지 않는다)."""
    if origin not in (Proposal.Origin.MANUAL, Proposal.Origin.MCP):
        raise ValueError(f"propose: origin {origin!r} 은 규칙 경로(`propose_rule`)의 몫이다")
    try:
        act = actions.find(action_key)
    except actions.UnknownAction as error:
        raise InvalidArgs("모르는 동작", fields={"action": ["unknown"]}) from error
    target = act.target_of(payload)
    if principal.user_id is None:  # 사람 요청자만 — 클라이언트 단독 토큰은 근원이 될 수 없다
        raise refuse(
            SessionRequired("사람 사용자만 제안할 수 있다"), act.scope, "requester", target=target
        )
    require(principal, act.scope, target)
    _require_storable(payload, draft_text=draft_text, reason=reason)
    if draft_text is None and act.draft_field is not None:
        raw = payload.get(act.draft_field)
        draft_text = raw if isinstance(raw, str) else ""
    at = now()
    with transaction.atomic():
        proposal = Proposal(
            action_key=act.key,
            target_type="" if target is None else _label(type(target)),
            target_id="" if target is None else str(target.pk),
            target_version=actions.version_of(target),
            payload=payload,
            draft_text=draft_text or "",
            reason="\n".join(reason.splitlines()[:3]),
            ai_run=ai_run,
            origin=origin,
            requested_by_user=principal.user_id,
            requested_via=_via(principal),
            requested_scopes=sorted(principal.scopes),
            expires_at=at + ttl(),
            created_at=at,
        )
        proposal.execution_key = proposal.pk
        proposal.executor_principal = f"ai:proposal:{proposal.pk}"
        proposal.save()
        _changed(proposal, "proposal.created", "", Proposal.Status.PENDING, origin=origin)
        _emit("ai.proposal.created", proposal_created, proposal, principal)
    return proposal


def _emit(name: str, signal: Signal, proposal: Proposal, actor: Principal | None = None) -> None:
    """제안 사건 — 상태를 쓴 트랜잭션 안. 동기 신호 인자는 그대로(`proposal=`)."""
    emit(
        name,
        payload={"proposal": proposal.pk},
        aggregate=proposal,
        actor=actor,
        signal=signal,
        sender=Proposal,
        signal_kwargs={"proposal": proposal},
    )


def auto_eligible(rule: Rule, act: actions.Action) -> bool:
    """자동 실행 자격 — 규칙이 켜져 있고 mode=auto 이고 동작이 사람 승인 강제가 아니다."""
    return rule.enabled and rule.mode == Rule.Mode.AUTO and act.approval != "human"


def auto_by(proposal: Proposal) -> str:
    return f"auto(rule={proposal.rule_id})"


def propose_rule(
    rule: Rule,
    origin: Principal,
    *,
    payload: Payload,
    draft_text: str | None = None,
    reason: str = "",
    ai_run: AiRun | None = None,
) -> Proposal:
    """규칙이 만든 제안. `origin` 은 규칙 owner 의 실효 주체(규칙 스코프 ∩ owner 역할).

    auto 자격이면 approved·decision_kind=auto 로 만든다 — 실행은 부른 쪽이 `execute` 로(커밋 뒤).
    """
    try:
        act = actions.find(rule.action_key)
    except actions.UnknownAction as error:
        raise InvalidArgs("모르는 동작", fields={"action": ["unknown"]}) from error
    target = act.target_of(payload)
    require(origin, act.scope, target)
    _require_storable(payload, draft_text=draft_text, reason=reason)
    if draft_text is None and act.draft_field is not None:
        raw = payload.get(act.draft_field)
        draft_text = raw if isinstance(raw, str) else ""
    auto = auto_eligible(rule, act)
    at = now()
    with transaction.atomic():
        proposal = Proposal(
            action_key=act.key,
            target_type="" if target is None else _label(type(target)),
            target_id="" if target is None else str(target.pk),
            target_version=actions.version_of(target),
            payload=payload,
            draft_text=draft_text or "",
            reason="\n".join(reason.splitlines()[:3]),
            ai_run=ai_run,
            rule=rule,
            origin=Proposal.Origin.RULE,
            requested_scopes=sorted(origin.scopes),
            rule_owner_user=rule.owner,
            expires_at=at + ttl(),
            created_at=at,
        )
        if auto:
            proposal.status = Proposal.Status.APPROVED
            proposal.decision_kind = Proposal.DecisionKind.AUTO
            proposal.decided_at = at
        proposal.execution_key = proposal.pk
        proposal.executor_principal = f"ai:proposal:{proposal.pk}"
        proposal.save()
        _changed(proposal, "proposal.created", "", Proposal.Status.PENDING, origin=proposal.origin)
        _emit("ai.proposal.created", proposal_created, proposal, origin)
        if auto:
            _changed(
                proposal,
                "proposal.approved",
                Proposal.Status.PENDING,
                Proposal.Status.APPROVED,
                decided_by=auto_by(proposal),
            )
            _emit("ai.proposal.decided", proposal_decided, proposal, origin)
    return proposal


# ── 결정 ──────────────────────────────────────────────────────────────────


def _load(proposal_id: str) -> Proposal:
    try:
        return get_scoped(Proposal, proposal_id)
    except Proposal.DoesNotExist as error:
        raise NotFound("제안이 없다") from error


def _target(proposal: Proposal) -> tuple[models.Model | None, bool]:
    """(대상 행, 사라졌나). 문맥 테넌트 밖의 행은 사라진 것과 같다."""
    if not proposal.target_type:
        return None, False
    row = actions.fetch_target(apps.get_model(proposal.target_type), proposal.target_id)
    return row, row is None


def _decider(principal: Principal, proposal: Proposal) -> None:
    """결정 자격 — 웹 세션, 스코프, 자기 결정 아님. 거부는 보안 기록."""
    if principal.iss != SESSION_ISSUER or principal.via != "web" or principal.user_id is None:
        raise refuse(
            SessionRequired("결정은 키트 웹 세션에서만 한다"),
            DECIDE_ACTION,
            "session_required",
            target=proposal,
        )
    require(principal, DECIDE_SCOPE, proposal)
    if principal.user_id in {proposal.requested_by_user, proposal.rule_owner_user} - {""}:
        raise refuse(
            SelfApproval("자기 요청은 결정할 수 없다"),
            DECIDE_ACTION,
            "self_approval",
            target=proposal,
        )


def approve(
    principal: Principal,
    proposal_id: str,
    *,
    draft_text: str | None = None,
    version: int | None = None,
    note: str = "",
) -> Proposal:
    """승인(초안을 고칠 수 있다) 뒤 바로 실행한다. 돌려주는 제안은 실행 뒤 상태."""
    proposal = _load(proposal_id)
    _decider(principal, proposal)
    act = actions.find(proposal.action_key)
    target, _ = _target(proposal)
    require(principal, act.scope, target)
    _require_storable(draft_text=draft_text, note=note)
    at = now()
    values: dict[str, object] = {
        "status": Proposal.Status.APPROVED,
        "version": F("version") + 1,
        "decided_by_user": principal.user_id,
        "decided_at": at,
        "decision_note": note,
        "decision_kind": Proposal.DecisionKind.HUMAN,
    }
    if draft_text is not None and draft_text != proposal.draft_text:
        if act.draft_field is None:
            raise InvalidArgs("이 동작은 초안을 고칠 수 없다", fields={"draft_text": ["read_only"]})
        payload = dict(proposal.payload)
        payload[act.draft_field] = draft_text
        values.update(draft_text=draft_text, payload=payload, edited=True)
    with transaction.atomic():
        won = scoped_update(
            Proposal.objects.filter(
                pk=proposal.pk,
                status=Proposal.Status.PENDING,
                version=proposal.version if version is None else version,
                expires_at__gt=at,
            ),
            **values,
        )
        if won == 0:
            raise ProposalConflict("이미 결정됐거나 바뀌었거나 만료된 제안이다")
        proposal.refresh_from_db()
        _changed(
            proposal,
            "proposal.approved",
            Proposal.Status.PENDING,
            Proposal.Status.APPROVED,
            edited=proposal.edited,
        )
        _emit("ai.proposal.decided", proposal_decided, proposal, principal)
    return execute(proposal.pk)


def reject(
    principal: Principal, proposal_id: str, *, note: str, version: int | None = None
) -> Proposal:
    proposal = _load(proposal_id)
    _decider(principal, proposal)
    _require_storable(note=note)
    with transaction.atomic():
        won = scoped_update(
            Proposal.objects.filter(
                pk=proposal.pk,
                status=Proposal.Status.PENDING,
                version=proposal.version if version is None else version,
                expires_at__gt=now(),
            ),
            status=Proposal.Status.REJECTED,
            version=F("version") + 1,
            decided_by_user=principal.user_id,
            decided_at=now(),
            decision_note=note,
            decision_kind=Proposal.DecisionKind.HUMAN,
        )
        if won == 0:
            raise ProposalConflict("이미 결정됐거나 바뀌었거나 만료된 제안이다")
        proposal.refresh_from_db()
        _changed(proposal, "proposal.rejected", Proposal.Status.PENDING, Proposal.Status.REJECTED)
        _emit("ai.proposal.decided", proposal_decided, proposal, principal)
    return proposal


# ── 실행 ──────────────────────────────────────────────────────────────────


def _member(user_id: str, scopes_cap: list[str] | None = None) -> Principal | None:
    """지금 이 테넌트의 활성 멤버 주체(역할 스코프, `scopes_cap` 이 있으면 그것과 교집합)."""
    tenant = current_tenant()
    membership = Membership.objects.filter(
        tenant=tenant, user_id=user_id, status=Membership.Status.ACTIVE
    ).first()
    if membership is None:
        return None
    held = membership_scopes(membership.pk)
    scopes = held if scopes_cap is None else intersect(normalize(scopes_cap), held)
    return Principal(
        iss=SESSION_ISSUER,
        sub=user_id,
        kind="user",
        via="web",
        user_id=user_id,
        tenant_id=tenant.pk,
        membership_id=membership.pk,
        scopes=scopes,
    )


def _origin(proposal: Proposal) -> Principal | None:
    """권한의 근원 — mcp·manual 은 요청자(요청 당시 상한 ∩ 지금 역할), rule 은 규칙 owner
    (규칙 스코프 ∩ owner 지금 역할)."""
    if proposal.origin in (Proposal.Origin.MANUAL, Proposal.Origin.MCP):
        return _member(proposal.requested_by_user, list(proposal.requested_scopes))
    if proposal.origin == Proposal.Origin.RULE and proposal.rule is not None:
        return rule_origin(proposal.rule)
    return None


def rule_origin(rule: Rule) -> Principal | None:
    """규칙 owner 의 실효 주체(비활성·멤버십 정지면 None)."""
    return _member(rule.owner, list(rule.scopes))


def rule_member(user_id: str) -> Principal | None:
    """규칙 owner 의 지금 역할 그대로(상한 없음) — 규칙 바꾸기 검사용."""
    return _member(user_id)


def _finish(proposal: Proposal, status: str, **values: object) -> Proposal:
    with transaction.atomic():
        # 주인 조건(E2 #81) — 집을 때의 attempts AND 임대 마감. 늦은 실행자는 새 주인을 덮지 않는다.
        mine = lease_held(Q(attempts=proposal.attempts), field=LEASE_FIELD)
        done = scoped_update(
            Proposal.objects.filter(Q(pk=proposal.pk, status=Proposal.Status.EXECUTING) & mine),
            status=status,
            version=F("version") + 1,
            lease_until=None,
            executed_at=now(),
            **values,
        )
        proposal.refresh_from_db()
        if done:
            more: dict[str, JSONValue] = {}
            if isinstance(failure := values.get("failure"), str):
                more["failure"] = failure
            _changed(proposal, f"proposal.{status}", Proposal.Status.EXECUTING, status, **more)
            _emit("ai.proposal.executed", proposal_executed, proposal)
    return proposal


def _fail(
    proposal: Proposal, failure: str, scope: str = "", target: models.Model | None = None
) -> Proposal:
    if scope:  # 권한 거부는 보안 기록
        record_security(scope, failure, target=target, meta={"proposal": proposal.pk})
    return _finish(proposal, Proposal.Status.FAILED, failure=failure)


def _claim(proposal_id: str) -> Proposal | None:
    """approved → executing, 또는 임대가 끝난 executing 을 다시 잡는다. 못 잡으면 None."""
    at = now()
    until = at + lease()
    claimed = scoped_update(
        Proposal.objects.filter(pk=proposal_id, status=Proposal.Status.APPROVED, expires_at__gt=at),
        status=Proposal.Status.EXECUTING,
        version=F("version") + 1,
        lease_until=until,
        attempts=F("attempts") + 1,
    )
    if claimed == 0:
        claimed = lease_take_over(
            Proposal.objects,
            proposal_id,
            Proposal.Status.EXECUTING,
            at=at,
            until=until,
            field=LEASE_FIELD,
        )
    if claimed == 0:
        return None
    return get_scoped(Proposal, proposal_id)


def execute(proposal_id: str) -> Proposal:
    """승인된 제안을 실행한다(이미 다른 쪽이 잡았거나 끝났으면 그 상태 그대로 돌려준다)."""
    proposal = _claim(proposal_id)
    if proposal is None:
        return _load(proposal_id)
    act = actions.find(proposal.action_key)
    target, gone = _target(proposal)
    origin = _origin(proposal)
    if origin is None:
        return _fail(proposal, "origin_inactive")
    # 실행 직전 검사 — 모든 시도(재시도 포함). 권한은 시도마다 지금 것으로 다시 본다.
    if proposal.decision_kind == Proposal.DecisionKind.AUTO and (
        proposal.rule is None or not auto_eligible(proposal.rule, act)
    ):  # 자동 자격 재확인 — 승인으로 넘기지 않는다(규칙이 다시 걸리면 새로 제안)
        return _fail(proposal, "auto_revoked")
    if not check(origin, act.scope, target):
        return _fail(proposal, "forbidden", act.scope, target)
    if proposal.decision_kind == Proposal.DecisionKind.HUMAN:
        approver = _member(proposal.decided_by_user)
        if approver is None or not check(approver, act.scope, target):
            return _fail(proposal, "approver_revoked", act.scope, target)
    if gone or (
        # 판 비교는 첫 시도만 — 재시도 때의 다른 판은 첫 시도 자신의 효과일 수 있다
        proposal.attempts == 1 and actions.version_of(target) != proposal.target_version
    ):
        return _fail(proposal, "target_changed")
    executor = Principal(
        iss=EXECUTOR_ISSUER,
        sub=f"proposal:{proposal.pk}",
        kind="ai",
        via="ai",
        tenant_id=proposal.tenant_id,
        membership_id=origin.membership_id,
        scopes=origin.scopes,
        display=proposal.executor_principal,
    )
    meta: dict[str, object] = {
        "proposal": proposal.pk,
        "approved_by": auto_by(proposal)
        if proposal.decision_kind == Proposal.DecisionKind.AUTO
        else proposal.decided_by_user,
        "rule": proposal.rule_id,
        "requested_by": proposal.requested_by_user,
        "ai_draft": proposal.ai_run_id is not None,
    }
    depth = 0
    if proposal.origin == Proposal.Origin.RULE:
        parent = RuleRun.objects.filter(proposal=proposal).values_list("depth", flat=True).first()
        depth = (parent or 0) + 1
    token = chain_depth.set(depth)
    try:
        return _run(proposal, act, executor, meta)
    finally:
        chain_depth.reset(token)


def _run(
    proposal: Proposal, act: actions.Action, executor: Principal, meta: dict[str, object]
) -> Proposal:
    with audit_context(executor, meta=meta):
        try:
            result = act.execute(
                ActionContext(executor, proposal.execution_key, proposal), dict(proposal.payload)
            )
        except KitError as error:
            return _fail(proposal, error.code)
        except Exception:
            log.exception("제안 %s 실행 실패", proposal.pk)
            return _fail(proposal, "internal_error")
    return _finish(proposal, Proposal.Status.EXECUTED, result=result)


def sweep() -> dict[str, int]:
    """워커 몫(문맥 테넌트): 만료 표시, 남은 approved 실행, 임대가 끝난 executing 재실행."""
    at = now()
    expired = scoped_update(
        Proposal.objects.filter(
            status__in=[Proposal.Status.PENDING, Proposal.Status.APPROVED], expires_at__lte=at
        ),
        status=Proposal.Status.EXPIRED,
        version=F("version") + 1,
    )
    due = Proposal.objects.filter(
        models.Q(status=Proposal.Status.APPROVED)
        | lease_expired(Proposal.Status.EXECUTING, at, field=LEASE_FIELD)
    ).values_list("pk", flat=True)
    ran = 0
    for pk in list(due[:100]):
        if execute(pk).status in (Proposal.Status.EXECUTED, Proposal.Status.FAILED):
            ran += 1
    return {"expired": expired, "executed": ran}
