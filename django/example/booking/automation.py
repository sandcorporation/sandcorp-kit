"""데모 자동화 규칙 넷(spec/modules/ai.md 「데모」) — 이벤트·동작·규칙 설치.

| 규칙 | 트리거 | 동작 | mode |
|---|---|---|---|
| 신규 예약 분류 | `booking.created`(저장 신호 — 모든 입구) | `booking.classify` | auto |
| 미납 독촉 초안 | `booking.unpaid`(매일 10:00, 예약마다 1회) | `booking.remind_unpaid` | approve |
| 결석 연락 초안 | `booking.absent`(`mark_absent`) | `booking.contact_absent` 메일 | approve |
| 일일 요약 | `booking.daily`(매일 08:00 작업, 회차마다 한 번) | `booking.daily_summary` | auto |
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

from django.db import transaction
from django.db.models.signals import post_save
from django.dispatch import receiver

from booking.models import (
    CLASSIFY_BOOKING,
    REMIND_BOOKING,
    SUMMARIZE_BOOKING,
    UPDATE_BOOKING,
    Booking,
    DailySummary,
)
from booking.notify import ABSENT_CONTACT, UNPAID_REMINDER
from sandcorp_kit.ai import authored, rules
from sandcorp_kit.ai.actions import ActionContext, Payload, action
from sandcorp_kit.ai.models import Rule
from sandcorp_kit.ai.providers import JSON
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import current_tenant
from sandcorp_kit.core.errors import InvalidArgs, NotFound
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.core.scoped import get_scoped
from sandcorp_kit.notify import service as notify
from sandcorp_kit.perm.check import require

LABELS = ("trial", "regular", "makeup", "other")
# 신청 뒤 이만큼 지나도 확정(결제)이 없으면 독촉 초안 — 만료(2일)보다 먼저.
UNPAID_AFTER = timedelta(days=1)

CREATED = "booking.created"
UNPAID = "booking.unpaid"
ABSENT = "booking.absent"
DAILY = "booking.daily"


# ── 이벤트 ────────────────────────────────────────────────────────────────


def booking_fields(booking: Booking) -> dict[str, JSON]:
    return {
        "booking": booking.pk,
        "status": booking.status,
        "course": booking.course.name,
        "student": booking.student.name,
        "memo": booking.memo,
    }


@receiver(post_save, sender=Booking, dispatch_uid="booking.automation.created")
def _booking_created(sender: type[Booking], instance: Booking, created: bool, **_: object) -> None:
    """예약 저장 신호 — 화면·API·가져오기·관리자 어느 입구로 만들어도 걸린다(`bulk_create` 제외)."""
    if created:
        rules.fire(CREATED, fields=booking_fields(instance), dedupe=f"booking:{instance.pk}")


def mark_absent(principal: Principal, booking_id: int) -> Booking:
    """결석 표시(담당 강사·원장). 처음 표시할 때만 규칙이 걸린다."""
    require(principal, UPDATE_BOOKING)
    with transaction.atomic():
        try:
            found = get_scoped(Booking, booking_id)
        except Booking.DoesNotExist as error:
            raise NotFound("예약이 없다") from error
        booking = Booking.objects.select_for_update().filter(pk=found.pk).first() or found
        require(principal, UPDATE_BOOKING, booking)
        if booking.absent_at is None:
            booking.absent_at = now()
            booking.save(update_fields=["absent_at"])
            rules.fire(ABSENT, fields=booking_fields(booking), dedupe=f"booking:{booking.pk}")
    return booking


def fire_unpaid(at: datetime) -> int:
    """`at - UNPAID_AFTER` 전에 신청하고 아직 확정 안 된 예약마다 `booking.unpaid`(예약마다 1회)."""
    count = 0
    due = Booking.objects.filter(
        status=Booking.Status.REQUESTED, created_at__lte=at - UNPAID_AFTER
    ).select_related("course", "student")
    for booking in due.order_by("pk"):
        count += len(
            rules.fire(UNPAID, fields=booking_fields(booking), dedupe=f"booking:{booking.pk}")
        )
    return count


def fire_daily(day: date, dedupe: str) -> int:
    from booking.dashboard import today_counts

    return len(rules.fire(DAILY, fields=today_counts(day), dedupe=dedupe))


# ── 동작 ──────────────────────────────────────────────────────────────────


def _booking(payload: Payload) -> Booking:
    pk = payload.get("booking")
    if not isinstance(pk, int) or isinstance(pk, bool):
        raise InvalidArgs("예약 번호가 필요하다", fields={"booking": ["required"]})
    try:
        return get_scoped(Booking, pk)
    except Booking.DoesNotExist as error:
        raise NotFound("예약이 없다") from error


@action(CLASSIFY_BOOKING, scope=CLASSIFY_BOOKING, target=_booking)
def classify(ctx: ActionContext, payload: Payload) -> JSON:
    """예약에 분류 꼬리표를 단다(모르는 값은 other)."""
    label = payload.get("label")
    tag = label if isinstance(label, str) and label in LABELS else "other"
    with transaction.atomic():
        booking = _booking(payload)
        require(ctx.principal, CLASSIFY_BOOKING, booking)
        if booking.tag != tag:
            booking.tag = tag
            booking.save(update_fields=["tag"])
        authored.mark(
            booking,
            "tag",
            ai_run=ctx.proposal.ai_run,
            proposal=ctx.proposal,
            edited=ctx.proposal.edited,
        )
    return {"booking": booking.pk, "tag": tag}


def _mail(ctx: ActionContext, payload: Payload, template: str) -> JSON:
    body = payload.get("body")
    if not isinstance(body, str) or not body.strip():
        raise InvalidArgs("본문이 비었다", fields={"body": ["required"]})
    booking = _booking(payload)
    require(ctx.principal, REMIND_BOOKING, booking)
    student = booking.student
    if not student.email:
        raise InvalidArgs("수강생 메일 주소가 없다", fields={"email": ["required"]})
    notify.send(
        template,
        to=student.email,
        vars={
            "academy": current_tenant().name,
            "student": student.name,
            "course": booking.course.name,
            "body": body,
        },
        related=booking,
        idempotency_key=f"proposal:{ctx.execution_key}",
    )
    return {"booking": booking.pk, "sent": template}


def _preview(payload: Payload) -> JSON:
    booking = _booking(payload)
    return {"to": booking.student.name, "course": booking.course.name, "body": payload.get("body")}


@action(
    "booking.remind_unpaid",
    scope=REMIND_BOOKING,
    target=_booking,
    preview=_preview,
    draft_field="body",
)
def remind_unpaid(ctx: ActionContext, payload: Payload) -> JSON:
    """미납 예약의 수강생에게 독촉 메일을 보낸다."""
    return _mail(ctx, payload, UNPAID_REMINDER)


@action(
    "booking.contact_absent",
    scope=REMIND_BOOKING,
    target=_booking,
    preview=_preview,
    draft_field="body",
)
def contact_absent(ctx: ActionContext, payload: Payload) -> JSON:
    """결석한 수강생에게 연락 메일을 보낸다."""
    return _mail(ctx, payload, ABSENT_CONTACT)


@action("booking.daily_summary", scope=SUMMARIZE_BOOKING, draft_field="text")
def daily_summary(ctx: ActionContext, payload: Payload) -> JSON:
    """그날 요약을 대시보드에 남긴다(같은 날은 덮는다)."""
    day, text = payload.get("date"), payload.get("text")
    if not isinstance(day, str) or not isinstance(text, str) or not text.strip():
        raise InvalidArgs("날짜·요약이 필요하다", fields={"text": ["required"]})
    with transaction.atomic():
        summary = DailySummary.objects.filter(date=date.fromisoformat(day)).first()
        if summary is None:
            summary = DailySummary(date=date.fromisoformat(day), text=text)
        summary.text = text
        summary.save()
        authored.mark(
            summary,
            "text",
            ai_run=ctx.proposal.ai_run,
            proposal=ctx.proposal,
            edited=ctx.proposal.edited,
        )
    return {"date": day}


# ── 설치 ──────────────────────────────────────────────────────────────────


def _ensure(owner: Principal, name: str, **spec: object) -> Rule:
    found = Rule.objects.filter(name=name).first()
    if found is not None:
        return found
    return rules.save_rule(
        owner,
        name=name,
        trigger=str(spec["trigger"]),
        condition=spec.get("condition", []),
        purpose=str(spec["purpose"]),
        action_key=str(spec["action_key"]),
        mode=str(spec["mode"]),
        scopes=[str(spec["scope"])],
    )


def install_rules(owner: Principal) -> list[Rule]:
    """데모 규칙 넷을 지금 학원에 깐다(owner = 원장 웹 세션). 같은 이름이 있으면 그대로."""
    requested = [{"field": "status", "op": "eq", "value": Booking.Status.REQUESTED.value}]
    return [
        _ensure(
            owner,
            "신규 예약 분류",
            trigger=CREATED,
            condition=requested,
            purpose="classify.booking",
            action_key=CLASSIFY_BOOKING,
            mode=Rule.Mode.AUTO,
            scope=CLASSIFY_BOOKING,
        ),
        _ensure(
            owner,
            "미납 독촉 초안",
            trigger=UNPAID,
            purpose="remind.unpaid",
            action_key="booking.remind_unpaid",
            mode=Rule.Mode.APPROVE,
            scope=REMIND_BOOKING,
        ),
        _ensure(
            owner,
            "결석 연락 초안",
            trigger=ABSENT,
            purpose="contact.absent",
            action_key="booking.contact_absent",
            mode=Rule.Mode.APPROVE,
            scope=REMIND_BOOKING,
        ),
        _ensure(
            owner,
            "일일 요약",
            trigger=DAILY,
            purpose="summary.daily",
            action_key="booking.daily_summary",
            mode=Rule.Mode.AUTO,
            scope=SUMMARIZE_BOOKING,
        ),
    ]
