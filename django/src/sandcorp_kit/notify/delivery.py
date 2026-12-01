"""Outbox topic `notify.send` 처리기 — `Message` 하나를 채널로 보낸다."""

from __future__ import annotations

import logging
from datetime import timedelta

from django.core.exceptions import ImproperlyConfigured
from django.db import IntegrityError, transaction
from django.dispatch import Signal

from sandcorp_kit.core import outbox, phone
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.errors import Rejected, Transient
from sandcorp_kit.core.events import emit
from sandcorp_kit.core.models import Outbox
from sandcorp_kit.core.scoped import get_scoped
from sandcorp_kit.notify import signals
from sandcorp_kit.notify.channels import LOOKUP, TRACKS_DELIVERY, Delivery, SendResult
from sandcorp_kit.notify.models import PHONE_CHANNELS, ChannelKind, Message, Template
from sandcorp_kit.notify.slots import channel

TOPIC = "notify.send"
STATUS_TOPIC = "notify.status"
# 접수 뒤 상태 조회 시각(접수부터 분). 마지막에도 미확정이면 unknown·운영 알림.
STATUS_AFTER_MINUTES = (10, 30, 120, 360, 1440)
# 결과 웹훅이 예약한 조회(뒤따르는 조회를 더 잡지 않는다).
WEBHOOK_STEP = -1

ops = logging.getLogger("sandcorp_kit.ops")
log = logging.getLogger(__name__)

_FINAL = (Message.Status.ACCEPTED, Message.Status.DELIVERED)


def _message(row: Outbox) -> Message:
    return get_scoped(Message, int(str(row.payload["message_id"])))


def _emit(name: str, signal: Signal, message: Message, **extra: object) -> None:
    """메시지 사건 — 상태를 쓴 트랜잭션 안. 봉투는 id 만(오류 원문은 동기 신호에만)."""
    emit(
        name,
        payload={"message": message.pk},
        aggregate=message,
        signal=signal,
        sender=Message,
        signal_kwargs={"message": message, **extra},
    )


def _accept(message: Message, result: SendResult) -> None:
    with transaction.atomic():
        message.status = Message.Status.ACCEPTED
        message.provider_id = result.provider_id
        message.accepted_at = now()
        message.error = ""
        message.save(update_fields=["status", "provider_id", "accepted_at", "error"])
        _emit("notify.message.sent", signals.message_sent, message)
        if channel.supports(TRACKS_DELIVERY, message.channel):
            schedule_status(message, 0)


def schedule_status(message: Message, step: int) -> None:
    """접수 뒤 `STATUS_AFTER_MINUTES[step]` 분에 상태를 조회한다(웹훅 누락 복구, jobs 비의존)."""
    accepted = message.accepted_at or now()
    outbox.enqueue(
        STATUS_TOPIC,
        {"message_id": message.pk, "step": step},
        idempotency_key=f"status:{message.pk}:{step}",
        due_at=accepted + timedelta(minutes=STATUS_AFTER_MINUTES[step]),
    )


def _fail(message: Message, status: str, error: str, *, fall: bool = True) -> None:
    with transaction.atomic():
        message.status = status
        message.error = error[:2000]
        message.save(update_fields=["status", "error"])
        if status == Message.Status.FAILED:
            _emit("notify.message.failed", signals.message_failed, message, error=error)
            if fall:
                fall_back(message)


def fall_back(message: Message) -> Message | None:
    """알림톡 최종 실패 → 키트가 대체 문구로 SMS/LMS 를 한 번 만든다(`fallback_of` 유일).

    어느 키로 넘어가는지는 Slot 대체 사슬(`channel.chain`), `sms` 는 길이에 따라 `lms`.
    """
    chain = channel.chain(message.channel)
    if len(chain) < 2 or not message.template.fallback_template:
        return None
    from sandcorp_kit.notify.service import opted_out, queue_message, render, text_channel

    # 대체 발송도 발송 입구와 같은 수신 거부 검사(광고는 모든 채널에서 거른다, §4 M6) —
    # canonical + 원문 대조(M0.2 ⑥).
    try:
        phone.read(message.recipient)
    except phone.InvalidPhone:
        return None  # 같은 번호로 대체할 수 없다(M0.2 ⑥)
    if message.template.purpose == Template.Purpose.AD and opted_out(message.recipient):
        log.info("알림 %s: 수신 거부 받는이 — 대체 발송 안 함", message.pk)
        return None

    body = render(message.template.fallback_template, message.vars)
    fallback = Message(
        recipient=message.recipient,
        channel=text_channel(body) if chain[1] in (ChannelKind.SMS, ChannelKind.LMS) else chain[1],
        template=message.template,
        vars=message.vars,
        body=body,
        idempotency_key=f"fallback:{message.pk}",
        related_type=message.related_type,
        related_id=message.related_id,
        fallback_of=message,
    )
    try:
        with transaction.atomic():
            return queue_message(fallback, now())
    except IntegrityError:
        return None  # 이미 대체했다
    except phone.InvalidPhone as error:  # 새 채널의 정책이 거부 — 원 메시지 failed 그대로
        ops.warning("알림 %s: 대체 채널 %s 정책 거부(%s)", message.pk, fallback.channel, error)
        return None


class SendHandler:
    def send(self, row: Outbox) -> None:
        message = _message(row)
        if message.status not in (Message.Status.QUEUED, Message.Status.SENDING):
            return  # 취소됐거나 이미 끝남 — 할 일 없음
        message.status = Message.Status.SENDING
        message.attempts += 1
        message.save(update_fields=["status", "attempts"])
        if message.channel in PHONE_CHANNELS:
            try:
                phone.read(message.recipient)
            except phone.InvalidPhone as error:  # 옛 대기 행 — 같은 번호로 대체할 수 없다
                _fail(message, Message.Status.FAILED, error.code, fall=False)
                raise
        try:
            result = channel.resolve(message.channel).send(message)
        except Transient as error:
            message.status = Message.Status.QUEUED
            message.error = str(error)[:2000]
            message.save(update_fields=["status", "error"])
            raise
        except Rejected as error:
            _fail(message, Message.Status.FAILED, str(error))
            raise
        except ImproperlyConfigured as error:  # 설정 오류 — failed, 대체 발송 금지(C2)
            _fail(message, Message.Status.FAILED, f"설정 오류({type(error).__name__})", fall=False)
            raise
        # NeedsHuman(보냈는지 모름)은 그대로 올린다 — 워커가 unknown, `failed()` 가 Message unknown.
        _accept(message, result)

    def lookup(self, row: Outbox) -> outbox.Seen:
        message = _message(row)
        if message.status in _FINAL or message.status == Message.Status.CANCELLED:
            return outbox.Seen.DONE
        if not channel.supports(LOOKUP, message.channel):
            return outbox.Seen.UNKNOWN
        found = channel.resolve(message.channel).lookup(message.idempotency_key)
        if found is None:
            return outbox.Seen.NOT_FOUND
        _accept(message, found)
        return outbox.Seen.DONE

    def failed(self, row: Outbox, error: str) -> None:
        message = _message(row)
        if message.status in _FINAL or message.status == Message.Status.FAILED:
            return
        status = (
            Message.Status.UNKNOWN
            if row.status == Outbox.Status.UNKNOWN
            else (Message.Status.FAILED)
        )
        _fail(message, status, error)


class StatusHandler:
    """접수된 메시지의 최종 결과를 대행사 조회 API 로만 정한다(웹훅 본문은 믿지 않는다)."""

    def send(self, row: Outbox) -> None:
        message = _message(row)
        if message.status != Message.Status.ACCEPTED:
            return  # 이미 최종이거나 취소 — 남은 조회는 할 일 없이 끝난다
        result = channel.resolve(message.channel).status(message.provider_id)  # Transient → 재시도
        if result is Delivery.DELIVERED:
            with transaction.atomic():
                message.status = Message.Status.DELIVERED
                message.delivered_at = now()
                message.save(update_fields=["status", "delivered_at"])
                _emit("notify.message.delivered", signals.message_delivered, message)
            return
        if result is Delivery.FAILED:
            _fail(message, Message.Status.FAILED, "대행사 조회: 실패")
            return
        step = int(str(row.payload.get("step", 0)))
        if step == WEBHOOK_STEP:
            return
        if step + 1 < len(STATUS_AFTER_MINUTES):
            schedule_status(message, step + 1)
            return
        ops.error("알림 %s: 24시간 뒤에도 전달 미확정 — unknown", message.pk)
        _fail(message, Message.Status.UNKNOWN, "24시간 미확정")

    def lookup(self, row: Outbox) -> outbox.Seen:
        return outbox.Seen.NOT_FOUND  # 조회는 다시 해도 된다

    def failed(self, row: Outbox, error: str) -> None:
        ops.error("알림 상태 조회 %s 실패: %s", row.pk, error)
