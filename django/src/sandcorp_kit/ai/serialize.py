"""제안 직렬화 — `ai.http` 의 응답(`KitAiProposal`)과 앱 화면이 같이 쓴다. ninja 없이 적재된다."""

from __future__ import annotations

from sandcorp_kit.ai import actions
from sandcorp_kit.ai.labels import label
from sandcorp_kit.ai.models import Proposal


def action_label(key: str) -> str:
    """설정 `LABELS` → 동작 설명(`description`) → 키."""
    named = label(key)
    if named != key:
        return named
    try:
        return actions.find(key).description or key
    except actions.UnknownAction:
        return key


def proposal_json(proposal: Proposal) -> dict[str, object]:
    try:
        shown = actions.find(proposal.action_key).shown(dict(proposal.payload))
    except actions.UnknownAction:
        shown = None
    return {
        "id": proposal.pk,
        "action": proposal.action_key,
        "action_label": action_label(proposal.action_key),
        "target": {"type": proposal.target_type, "id": proposal.target_id}
        if proposal.target_type
        else None,
        "preview": shown,
        "draft_text": proposal.draft_text,
        "reason": proposal.reason,
        "ai_run": proposal.ai_run_id,
        "ai_draft": proposal.ai_run_id is not None,
        "origin": proposal.origin,
        "rule": proposal.rule_id,
        "requested_by_user": proposal.requested_by_user,
        "requested_via": proposal.requested_via,
        "status": proposal.status,
        "version": proposal.version,
        "decision_kind": proposal.decision_kind or None,
        "decided_by_user": proposal.decided_by_user or None,
        "decided_at": None if proposal.decided_at is None else proposal.decided_at.isoformat(),
        "decision_note": proposal.decision_note,
        "edited": proposal.edited,
        "failure": proposal.failure or None,
        "result": proposal.result,
        "expires_at": proposal.expires_at.isoformat(),
        "created_at": proposal.created_at.isoformat(),
    }
