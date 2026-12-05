"""데모 문의 답장 — AI 초안을 승인 큐에 올리고, 승인되면 메일을 보낸다(spec/modules/ai.md 「데모」).

1. 직원 A 가 `draft_reply` — `reply.inquiry`(fake 제공자) 초안으로 `inquiry.reply` 제안(pending).
2. 직원 B 가 `/kit/ai/proposals/{id}/approve`(초안 수정 가능) — 웹 세션·최근 인증, A 는 못 한다.
3. 실행 주체(AI)가 `answer` — 메일 한 통(멱등 키 = 제안 id)과 문의 `answered`.

같은 흐름이 문의함 모듈(`sandcorp_kit.inquiry`) 위에도 얹힌다(아래 「문의함 어댑터」): 모듈은 AI 를
모르고, 이 파일이 `privacy.reveal` 로 본문을 열어 초안을 만들고 승인되면 모듈 `reply` 를 부른다.
"""

from __future__ import annotations

from collections.abc import Iterable

from django.db import transaction

from booking.models import REPLY_INQUIRY, Inquiry
from booking.notify import INQUIRY_REPLY
from sandcorp_kit.ai import authored, queue, service
from sandcorp_kit.ai.actions import ActionContext, Payload, action
from sandcorp_kit.ai.models import AiRun, Proposal
from sandcorp_kit.ai.providers import JSON
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.errors import InvalidArgs, NotFound
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.core.scoped import get_scoped
from sandcorp_kit.inquiry import service as kit_inquiry
from sandcorp_kit.inquiry.models import SCOPE_HANDLE
from sandcorp_kit.inquiry.models import Inquiry as KitInquiry
from sandcorp_kit.notify import service as notify
from sandcorp_kit.perm.check import require
from sandcorp_kit.privacy.retention import Linked, ScrubRows
from sandcorp_kit.privacy.reveal import require_reason, reveal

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
            # 이름·연락처는 보내지 않는다. 본문은 `message` — `body` 는 pii 이름이라 `***` 가 된다.
            variables={"subject": inquiry.subject, "message": inquiry.body},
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


# --- 문의함 어댑터 — 키트 `Inquiry`(봉인 문의) 위의 AI 초안 → 다른 직원 승인 → 메일 답장 ---

KIT_PURPOSE = "reply.kit_inquiry"
KIT_REPLY = "kit_inquiry.reply"
KIT_REF = "kit_inquiry"  # `AiRun.input_ref` 앞머리 — 파기 연결이 이 꼴로 찾는다


def _kit_target(payload: Payload) -> KitInquiry:
    inquiry_id = payload.get("inquiry")
    if not isinstance(inquiry_id, str) or not inquiry_id:
        raise InvalidArgs("문의 번호가 필요하다", fields={"inquiry": ["required"]})
    try:
        return get_scoped(KitInquiry, inquiry_id)
    except KitInquiry.DoesNotExist as error:
        raise NotFound("문의가 없다") from error


def draft_kit_reply(principal: Principal, inquiry_id: str, *, reason: str) -> Proposal:
    """직원이 본문 원문을 `privacy.reveal` + 사유로 열어 AI 초안을 승인 큐에 올린다.

    AI 에는 본문만 간다(이름·연락처는 열지도 않는다). 열람은 접속기록 `reveal` 한 줄.
    """
    inquiry = _kit_target({"inquiry": inquiry_id})
    require(principal, SCOPE_HANDLE, inquiry)
    why = require_reason(reason)  # 사유 없이는 안 연다
    opened = reveal(principal, inquiry, ["body"], reason=why)
    run = service.raise_for(
        service.run(
            principal,
            KIT_PURPOSE,
            variables={"message": str(opened["body"])},
            input_ref=f"{KIT_REF}:{inquiry.pk}",
        )
    )
    text = run.output["text"] if isinstance(run.output, dict) else ""
    return queue.propose(
        principal,
        KIT_REPLY,
        payload={"inquiry": str(inquiry.pk), "body": str(text)},
        ai_run=run,
        reason=f"문의 {inquiry.pk} 답장 초안",
    )


def open_contact(principal: Principal, inquiry_id: str, *, reason: str) -> str:
    """이메일이 없는 문의의 연락처 원문을 `privacy.reveal` + 사유로 연다 — 접속기록 `reveal` 한 줄.

    직원이 그 글을 읽고 전화·메신저로 직접 답한다(메일 답장은 이메일이 있을 때만 켠다).
    """
    inquiry = _kit_target({"inquiry": inquiry_id})
    require(principal, SCOPE_HANDLE, inquiry)
    opened = reveal(principal, inquiry, ["contact"], reason=require_reason(reason))
    return str(opened["contact"])


def _kit_preview(payload: Payload) -> JSON:
    inquiry = _kit_target(payload)  # 이름·연락처 없이 번호·종류·초안만
    return {"inquiry": str(inquiry.pk), "kind": inquiry.kind, "body": payload.get("body")}


@action(
    KIT_REPLY,
    scope=SCOPE_HANDLE,
    target=_kit_target,
    preview=_kit_preview,
    approval="human",
    draft_field="body",
)
def kit_reply(ctx: ActionContext, payload: Payload) -> JSON:
    """승인된 초안을 모듈 `reply` 로 보낸다 — 호출자 키는 제안 id(같은 승인 재실행도 한 통)."""
    body = payload.get("body")
    if not isinstance(body, str) or not body.strip():
        raise InvalidArgs("답장 본문이 비었다", fields={"body": ["required"]})
    inquiry = _kit_target(payload)
    done = kit_inquiry.reply(
        ctx.principal, str(inquiry.pk), body, idempotency_key=ctx.execution_key
    )
    return {"inquiry": str(inquiry.pk), "status": done.inquiry.status, "message": done.message.pk}


def kit_copies(inquiry: KitInquiry) -> Iterable[Linked]:
    """문의함 파기 연결(`inquiry.retention.LINKS`) — 본문·초안이 복사된 `AiRun`·`Proposal`.

    사본을 만드는 `draft_kit_reply` 와 같은 변경에서 등록한다(`BookingConfig.ready`).
    """
    yield ScrubRows(
        Proposal.objects.filter(
            target_type=KitInquiry._meta.label_lower, target_id=str(inquiry.pk)
        ),
        {"payload": {}, "draft_text": "", "reason": "", "decision_note": ""},
    )
    yield ScrubRows(
        AiRun.objects.filter(input_ref=f"{KIT_REF}:{inquiry.pk}"),
        {"input_text": "", "output": None, "error": ""},
    )
