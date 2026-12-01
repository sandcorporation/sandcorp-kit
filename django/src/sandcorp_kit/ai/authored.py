"""「AI 초안」 표시 — `AiAuthored`(spec/modules/ai.md 「AI 초안 표시」).

AI 가 쓴 텍스트를 필드에 저장하는 동작은 같은 트랜잭션에서 `mark` 를 부른다. 사람이 나중에 그
필드를 고치는 서비스는 `touched` 를 부른다. UI 는 `badges(obj)` 로 필드마다 배지를 그린다.
"""

from __future__ import annotations

from typing import TypedDict

from django.db import models

from sandcorp_kit.ai.models import AiAuthored, AiRun, Proposal
from sandcorp_kit.core.clock import now


class Badge(TypedDict):
    ai_run: str | None
    proposal: str | None
    edited: bool


def _key(obj: models.Model) -> tuple[str, str]:
    return obj._meta.label_lower, str(obj.pk)


def mark(
    obj: models.Model,
    field: str,
    *,
    ai_run: AiRun | None,
    proposal: Proposal | None = None,
    edited: bool = False,
) -> AiAuthored:
    """`obj.field` 를 AI 가 썼다고 적는다(같은 필드는 한 줄 — 마지막 것으로 덮는다)."""
    if field not in {f.name for f in obj._meta.concrete_fields}:
        raise ValueError(f"AiAuthored: {obj._meta.label} 에 필드 {field} 가 없다")
    target_type, target_id = _key(obj)
    row = AiAuthored.objects.filter(
        target_type=target_type, target_id=target_id, field=field
    ).first()
    if row is None:
        row = AiAuthored(target_type=target_type, target_id=target_id, field=field)
    row.ai_run = ai_run
    row.proposal = proposal
    row.edited = edited
    row.updated_at = now()
    row.save()
    return row


def touched(obj: models.Model, field: str) -> None:
    """사람이 그 필드를 고쳤다 — 배지는 남기되 `edited=True`."""
    target_type, target_id = _key(obj)
    row = AiAuthored.objects.filter(
        target_type=target_type, target_id=target_id, field=field
    ).first()
    if row is not None and not row.edited:
        row.edited = True
        row.updated_at = now()
        row.save(update_fields=["edited", "updated_at"])


def badges(obj: models.Model) -> dict[str, Badge]:
    target_type, target_id = _key(obj)
    return {
        row.field: Badge(ai_run=row.ai_run_id, proposal=row.proposal_id, edited=row.edited)
        for row in AiAuthored.objects.filter(target_type=target_type, target_id=target_id)
    }
