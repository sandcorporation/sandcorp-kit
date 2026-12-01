"""Outbox topic `notify.send` 처리기 — `Message` 하나를 채널로 보낸다."""

from __future__ import annotations

import logging
from datetime import timedelta

from django.core.exceptions import ImproperlyConfigured
from django.db import IntegrityError, models, transaction
from django.db.models import Count
from django.dispatch import Signal

from sandcorp_kit.core import outbox, phone
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.conf import tenancy
from sandcorp_kit.core.errors import Rejected, Transient, config_failure
from sandcorp_kit.core.events import emit
from sandcorp_kit.core.ext.adapter import AccountRef
from sandcorp_kit.core.ext.bindings import Pending, RecordSource, Unassigned
from sandcorp_kit.core.ext.errors import RecordedAccountMissing
from sandcorp_kit.core.models import Outbox, Tenant
from sandcorp_kit.core.scoped import get_scoped, scoped_update
from sandcorp_kit.notify import signals
from sandcorp_kit.notify.channels import LOOKUP, TRACKS_DELIVERY, Channel, Delivery, SendResult
from sandcorp_kit.notify.models import (
    PHONE_CHANNELS,
    ChannelKind,
    Message,
    Template,
    WebhookEndpoint,
)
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


def _recorded(message: Message) -> Channel:
    """기록이 고정한 (어댑터, 계정 ID)의 채널 — 지금 테넌트 바인딩이 아니다(M0.1 「기록 해석」)."""
    return channel.resolve_recorded(
        message.channel,
        tenant=message.tenant if tenancy() == "multi" else None,
        adapter=message.adapter,
        account_id=message.account_id,
    )


def _missing(message: Message, error: ImproperlyConfigured, *, alert: str = "") -> None:
    """기록의 계정을 쓸 수 없다(설정에 없음·`TENANTS` 밖 등) — 다른 계정으로 대신하지 않고
    unknown·운영 알림.

    `alert` 는 예외를 올리지 않는 경로(lookup·상태 조회)의 운영 알림 경계 — send 경로는 예외를
    올려 워커가 같은 알림(`config_failure`)을 낸다."""
    ops.error("알림 %s: 고정된 계정을 찾지 못했다 — unknown (%s)", message.pk, error)
    _fail(message, Message.Status.UNKNOWN, f"설정 오류({type(error).__name__})", fall=False)
    if alert:
        config_failure(alert, error)


def _unpinned(message: Message) -> RecordedAccountMissing:
    """계정 칸이 빈 옛 행 — 첫 효과가 났을 수 있다(X04 마이그레이션이 정하지 못한 `sending` 등).
    지금 바인딩으로 고정해 재조회·재발송하지 않는다(M0.1 「기존 행」 — 빈 행은 unknown)."""
    return RecordedAccountMissing(
        f"알림 {message.pk}: 계정이 빈 옛 행 — kit_slots unassigned·assign 으로 정한다"
    )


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
        if channel.supports(TRACKS_DELIVERY, message.channel, recorded=message):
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


# 미확정 — 계정을 옮길 때 옛 계정 항목·웹훅 엔드포인트를 둘 동안(M0.1 「계정 옮기기」).
PENDING_STATUSES = (
    Message.Status.QUEUED,
    Message.Status.SENDING,
    Message.Status.ACCEPTED,
    Message.Status.UNKNOWN,
)


def pending_messages() -> list[Pending]:
    """`core.ext.records` — (테넌트, 어댑터, 계정 ID)마다 미확정 `Message` 수(모든 테넌트)."""
    every = Message._base_manager  # check_tenancy: allow — 점검·kit_slots accounts 는 모든 테넌트
    rows = (
        every.filter(status__in=PENDING_STATUSES)
        .values("tenant_id", "adapter", "account_id")
        .annotate(n=Count("pk"))
        .order_by("tenant_id", "adapter", "account_id")
    )
    return [
        Pending(
            "notify.message",
            str(r["tenant_id"]),
            channel.name,
            r["adapter"],
            r["account_id"],
            r["n"],
        )
        for r in rows
    ]


def _unassigned() -> models.Q:
    """미배정 — 계정이 빈 옛 행 중 첫 효과가 났을 수 있는 것. 새 코드는 `sending` 저장과 함께
    고정하므로 빈 `sending`·`accepted`·`unknown` 과 시도한 적 있는 빈 `queued` 는 모두 옛 행이다.
    시도한 적 없는 빈 `queued`(새 행 포함)는 첫 발송이 고정한다."""
    tried = models.Q(status=Message.Status.QUEUED, attempts__gt=0)
    return models.Q(adapter="") & (models.Q(status__in=UNASSIGNED_STATUSES) | tried)


UNASSIGNED_STATUSES = (Message.Status.SENDING, Message.Status.ACCEPTED, Message.Status.UNKNOWN)


def unassigned_records() -> list[Unassigned]:
    """`core.ext.records` — 계정이 빈 `Message`·`WebhookEndpoint`(모든 테넌트)."""
    every = Message._base_manager  # check_tenancy: allow — kit_slots unassigned 는 모든 테넌트
    messages = every.filter(_unassigned()).order_by("tenant_id", "pk")
    found = [
        Unassigned("notify.message", str(m.tenant_id), channel.name, m.channel, str(m.pk))
        for m in messages.only("pk", "tenant_id", "channel")
    ]
    hooks = WebhookEndpoint._base_manager  # check_tenancy: allow — 같은 까닭
    for e in hooks.filter(account_id="").order_by("tenant_id", "pk"):
        found.append(Unassigned("notify.webhook", str(e.tenant_id), channel.name, "", str(e.pk)))
    return found


def assign_records(tenant: Tenant, slot: str, key: str, ref: AccountRef) -> int:
    """미배정 행에 계정을 적는다 — 메시지는 그 채널(`key`), 엔드포인트는 어댑터가 비었거나 같은
    것(`TenantScoped` 가 아니라 테넌트를 직접 건다)."""
    if slot != channel.name:
        return 0
    fields = {"adapter": ref.adapter, "account_id": ref.id}
    messages = Message.objects.filter(_unassigned(), channel=key)
    count = scoped_update(messages, **fields)
    hooks = WebhookEndpoint.objects.filter(tenant=tenant, account_id="").filter(
        models.Q(adapter="") | models.Q(adapter=ref.adapter)
    )
    return count + hooks.update(adapter=ref.adapter, account_id=ref.id)


def record_source() -> RecordSource:
    return RecordSource(pending_messages, unassigned_records, assign_records)


class SendHandler:
    def send(self, row: Outbox) -> None:
        message = _message(row)
        if message.status not in (Message.Status.QUEUED, Message.Status.SENDING):
            return  # 취소됐거나 이미 끝남 — 할 일 없음
        if not message.adapter and message.status == Message.Status.SENDING:
            error = _unpinned(message)  # 옛 행이 보내다 멈춤 — 지금 바인딩으로 다시 보내지 않는다
            _missing(message, error)
            raise error
        message.status = Message.Status.SENDING
        message.attempts += 1
        pinned: list[str] = []
        if not message.adapter:  # 첫 발송 — 계정을 `sending` 과 같은 저장으로 고정한다
            try:
                ref = channel.pin(message.channel)
            except ImproperlyConfigured as error:
                message.save(update_fields=["status", "attempts"])
                _fail(
                    message, Message.Status.FAILED, f"설정 오류({type(error).__name__})", fall=False
                )
                raise
            message.adapter, message.account_id = ref.adapter, ref.id
            pinned = ["adapter", "account_id"]
        message.save(update_fields=["status", "attempts", *pinned])
        if message.channel in PHONE_CHANNELS:
            try:
                phone.read(message.recipient)
            except phone.InvalidPhone as error:  # 옛 대기 행 — 같은 번호로 대체할 수 없다
                _fail(message, Message.Status.FAILED, error.code, fall=False)
                raise
        try:
            result = _recorded(message).send(message)
        except RecordedAccountMissing as error:
            _missing(message, error)
            raise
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
        source = f"worker outbox:{row.topic}"
        if not message.adapter:
            # 계정이 빈 행 — 고정은 `sending` 과 같은 저장이라 이 행은 고정 전 옛 행이다. 지금
            # 바인딩은 앞 시도의 계정이 아닐 수 있다 — 재조회 없이 unknown·운영 알림(「기존 행」).
            if message.status == Message.Status.QUEUED:
                return outbox.Seen.NOT_FOUND  # 앞 시도가 내보내기 전에 되돌렸다 — 효과 없음
            _missing(message, _unpinned(message), alert=source)
            return outbox.Seen.UNKNOWN
        try:
            if not channel.supports(LOOKUP, message.channel, recorded=message):
                return outbox.Seen.UNKNOWN
            found = _recorded(message).lookup(message.idempotency_key)
        except ImproperlyConfigured as error:  # 기록 해석 거부 — 보냈는지 모르니 failed 가 아니다
            _missing(message, error, alert=source)
            return outbox.Seen.UNKNOWN
        if found is None:
            return outbox.Seen.NOT_FOUND
        _accept(message, found)
        return outbox.Seen.DONE

    def failed(self, row: Outbox, error: str) -> None:
        message = _message(row)
        if message.status in _FINAL or message.status in (
            Message.Status.FAILED,
            Message.Status.UNKNOWN,
        ):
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
        try:
            result = _recorded(message).status(message.provider_id)  # Transient → 재시도
        except ImproperlyConfigured as error:  # 기록 해석 거부 — 접수됐으니 failed 가 아니다
            _missing(message, error, alert=f"worker outbox:{row.topic}")
            return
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
