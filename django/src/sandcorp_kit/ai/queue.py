"""승인 큐(spec/modules/ai.md 「승인 큐」) — 제안 → 사람 결정 → 실행.

    p = queue.propose(principal, "inquiry.reply", payload={...}, draft_text=run_text, ai_run=run)
    queue.approve(session_principal, p.pk, draft_text="고친 문장")   # 결정 뒤 바로 실행한다
    queue.reject(session_principal, p.pk, note="…")

규칙:
- 제안 입구에서 요청자가 그 동작을 그 대상에 할 수 있어야 한다(아니면 거부·제안 0).
- 결정은 웹 세션 주체만(`session_required`), 요청자·규칙 owner 와 같은 `user_id` 는 거부
  (`self_approval`). 결정자도 그때 그 동작을 할 수 있어야 하고 스코프 `ai.approve` 가 있어야 한다.
- 상태는 조건부 갱신만 — 영향 0 이면 409 `proposal_conflict`(동시 승인·승인/반려 경합).
- 실행 직전 다시 검사(첫 시도만): 근원(요청자: 요청 당시 상한 ∩ 지금 역할)·승인자의 지금 권한·
  대상 판. 재시도(임대 만료 뒤 같은 키)는 검사 없이 같은 `execution_key` 로 다시 부른다.
"""

from __future__ import annotations

import logging
from datetime import timedelta

from django.apps import apps
from django.db import models, transaction
from django.db.models import F

from sandcorp_kit.ai import actions
from sandcorp_kit.ai.actions import ActionContext, Payload
from sandcorp_kit.ai.budget import ai_settings
from sandcorp_kit.ai.models import AiRun, Proposal
from sandcorp_kit.ai.signals import proposal_created, proposal_decided, proposal_executed
from sandcorp_kit.audit.context import audit_context
from sandcorp_kit.audit.record import JSONValue, record_change
from sandcorp_kit.audit.security import record_security, refuse
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import current_tenant
from sandcorp_kit.core.errors import InvalidArgs, KitError, NotFound
from sandcorp_kit.core.models import Membership, TenantScoped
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


class ProposalConflict(KitError):
    code = "proposal_conflict"
    status = 409


class SelfApproval(KitError):
    code = "self_approval"
    status = 403
    security = True


class SessionRequired(KitError):
    code = "session_required"
    status = 403
    security = True


def _int_setting(name: str, default: int) -> int:
    value = ai_settings().get(name, default)
    return value if isinstance(value, int) and not isinstance(value, bool) else default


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
        raise ValueError(f"propose: origin {origin!r} 은 규칙 경로(K20)의 몫이다")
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
        proposal_created.send(sender=Proposal, proposal=proposal)
    return proposal


# ── 결정 ──────────────────────────────────────────────────────────────────


def _load(proposal_id: str) -> Proposal:
    try:
        return get_scoped(Proposal, proposal_id)
    except Proposal.DoesNotExist as error:
        raise NotFound("제안이 없다") from error


def _target(proposal: Proposal) -> tuple[models.Model | None, bool]:
    """(대상 행, 사라졌나)."""
    if not proposal.target_type:
        return None, False
    model = apps.get_model(proposal.target_type)
    try:
        if issubclass(model, TenantScoped):
            return get_scoped(model, proposal.target_id), False
        manager = model._default_manager
        # check_tenancy: allow — 테넌트 없는 공용 모델(테넌트 행은 위 get_scoped)
        return manager.get(pk=proposal.target_id), False
    except model.DoesNotExist:
        return None, True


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
        proposal_decided.send(sender=Proposal, proposal=proposal)
    return execute(proposal.pk)


def reject(
    principal: Principal, proposal_id: str, *, note: str, version: int | None = None
) -> Proposal:
    proposal = _load(proposal_id)
    _decider(principal, proposal)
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
        proposal_decided.send(sender=Proposal, proposal=proposal)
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
    """권한의 근원 — mcp·manual 은 요청자(요청 당시 상한 ∩ 지금 역할)."""
    if proposal.origin in (Proposal.Origin.MANUAL, Proposal.Origin.MCP):
        return _member(proposal.requested_by_user, list(proposal.requested_scopes))
    return None  # rule 근원은 K20


def _finish(proposal: Proposal, status: str, **values: object) -> Proposal:
    with transaction.atomic():
        done = scoped_update(
            Proposal.objects.filter(pk=proposal.pk, status=Proposal.Status.EXECUTING),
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
            proposal_executed.send(sender=Proposal, proposal=proposal)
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
        claimed = scoped_update(
            Proposal.objects.filter(
                pk=proposal_id, status=Proposal.Status.EXECUTING, lease_until__lt=at
            ),
            lease_until=until,
            attempts=F("attempts") + 1,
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
    if proposal.attempts == 1:  # 실행 직전 검사 — 재시도는 같은 키로 다시 부르기만 한다
        if not check(origin, act.scope, target):
            return _fail(proposal, "forbidden", act.scope, target)
        if proposal.decision_kind == Proposal.DecisionKind.HUMAN:
            approver = _member(proposal.decided_by_user)
            if approver is None or not check(approver, act.scope, target):
                return _fail(proposal, "approver_revoked", act.scope, target)
        if gone or actions.version_of(target) != proposal.target_version:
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
        "approved_by": proposal.decided_by_user,
        "requested_by": proposal.requested_by_user,
        "ai_draft": proposal.ai_run_id is not None,
    }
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
        | models.Q(status=Proposal.Status.EXECUTING, lease_until__lt=at)
    ).values_list("pk", flat=True)
    ran = 0
    for pk in list(due[:100]):
        if execute(pk).status in (Proposal.Status.EXECUTED, Proposal.Status.FAILED):
            ran += 1
    return {"expired": expired, "executed": ran}
