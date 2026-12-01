"""데모 문의 답장 — AI 초안을 승인 큐에 올리고, 승인되면 메일을 보낸다(spec/modules/ai.md 「데모」).

1. 직원 A 가 `draft_reply` — `reply.inquiry`(fake 제공자) 초안으로 `inquiry.reply` 제안(pending).
2. 직원 B 가 `/kit/ai/proposals/{id}/approve`(초안 수정 가능) — 웹 세션·최근 인증, A 는 못 한다.
3. 실행 주체(AI)가 `answer` — 메일 한 통(멱등 키 = 제안 id)과 문의 `answered`.
"""

from __future__ import annotations

from django.db import transaction

from booking.models import REPLY_INQUIRY, Inquiry
from booking.notify import INQUIRY_REPLY
from sandcorp_kit.ai import authored, queue, service
from sandcorp_kit.ai.actions import ActionContext, Payload, action
from sandcorp_kit.ai.models import Proposal
from sandcorp_kit.ai.providers import JSON
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.errors import InvalidArgs, NotFound
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.core.scoped import get_scoped
from sandcorp_kit.notify import service as notify
from sandcorp_kit.perm.check import require

PURPOSE = "reply.inquiry"


def find(inquiry_id: object) -> Inquiry:
    if not isinstance(inquiry_id, int) or isinstance(inquiry_id, bool):
        raise InvalidArgs("문의 번호가 필요하다", fields={"inquiry": ["required"]})
    try:
        return get_scoped(Inquiry, inquiry_id)
    except Inquiry.DoesNotExist as error:
        raise NotFound("문의가 없다") from error


def draft_reply(principal: Principal, inquiry_id: int) -> Proposal:
    """AI 답장 초안을 만들어 승인 큐에 올린다. 한도 초과·제공자 실패면 오류(제안 0)."""
    require(principal, REPLY_INQUIRY)
    inquiry = find(inquiry_id)
    require(principal, REPLY_INQUIRY, inquiry)
    run = service.raise_for(
        service.run(
            principal,
            PURPOSE,
            variables={
                "student": inquiry.student.name,
                "subject": inquiry.subject,
                "body": inquiry.body,
            },
            input_ref=f"inquiry:{inquiry.pk}",
        )
    )
    text = run.output["text"] if isinstance(run.output, dict) else ""
    return queue.propose(
        principal,
        REPLY_INQUIRY,
        payload={"inquiry": inquiry.pk, "body": str(text)},
        ai_run=run,
        reason=f"문의 「{inquiry.subject}」에 대한 답장 초안",
    )


def answer(principal: Principal, inquiry: Inquiry, body: str, idempotency_key: str) -> Inquiry:
    """답장 메일을 쌓고 문의를 닫는다. 같은 키로 다시 불러도 메일은 한 통."""
    require(principal, REPLY_INQUIRY, inquiry)
    student = inquiry.student
    if not student.email:
        raise InvalidArgs("수강생 메일 주소가 없다", fields={"email": ["required"]})
    with transaction.atomic():
        notify.send(
            INQUIRY_REPLY,
            to=student.email,
            vars={"student": student.name, "subject": inquiry.subject, "body": body},
            related=inquiry,
            idempotency_key=f"proposal:{idempotency_key}",
        )
        if inquiry.status != Inquiry.Status.ANSWERED:
            inquiry.status = Inquiry.Status.ANSWERED
            inquiry.reply = body
            inquiry.answered_at = now()
            inquiry.save(update_fields=["status", "reply", "answered_at"])
    return inquiry


def _target(payload: Payload) -> Inquiry:
    return find(payload.get("inquiry"))


def _preview(payload: Payload) -> JSON:
    inquiry = _target(payload)
    return {"to": inquiry.student.name, "subject": inquiry.subject, "body": payload.get("body")}


@action(
    REPLY_INQUIRY,
    scope=REPLY_INQUIRY,
    target=_target,
    preview=_preview,
    approval="human",
    draft_field="body",
)
def reply(ctx: ActionContext, payload: Payload) -> JSON:
    """문의에 답장 메일을 보낸다."""
    body = payload.get("body")
    if not isinstance(body, str) or not body.strip():
        raise InvalidArgs("답장 본문이 비었다", fields={"body": ["required"]})
    with transaction.atomic():
        inquiry = answer(ctx.principal, _target(payload), body, ctx.execution_key)
        if ctx.proposal.ai_run_id is not None:  # AI 초안이 답장 필드에 들어갔다 → 배지
            authored.mark(
                inquiry,
                "reply",
                ai_run=ctx.proposal.ai_run,
                proposal=ctx.proposal,
                edited=ctx.proposal.edited,
            )
    return {"inquiry": inquiry.pk, "status": inquiry.status}
