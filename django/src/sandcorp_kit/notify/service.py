"""`notify.send` — 알림 한 건을 쌓는다(spec/modules/notify.md 「보내기」).

업무 변경과 같은 트랜잭션에서 부른다. `Message` 와 Outbox 행이 함께 생기고, 보내는 일은 커밋 뒤
워커가 한다. 롤백되면 둘 다 없다.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from datetime import datetime
from typing import Any, cast

from django.db import IntegrityError, models, transaction
from django.db.models import Q
from django.utils import timezone

from sandcorp_kit.core import outbox, phone
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.conf import kit_settings
from sandcorp_kit.core.errors import Conflict, InvalidArgs, NotFound
from sandcorp_kit.core.models import Outbox
from sandcorp_kit.notify.delivery import TOPIC
from sandcorp_kit.notify.length import text_kind
from sandcorp_kit.notify.models import (
    PHONE_CHANNELS,
    ChannelKind,
    Message,
    OptOut,
    Template,
    opt_out_key,
)

_VAR = re.compile(r"#\{([^{}]+)\}")


def render(text: str, values: Mapping[str, object]) -> str:
    """`#{이름}` 을 값으로 바꾼다. 빠진 변수가 있으면 `InvalidArgs`(발송 전 오류)."""
    missing = sorted({name for name in _VAR.findall(text) if name not in values})
    if missing:
        raise InvalidArgs(
            "템플릿 변수가 빠졌다", fields={f"vars.{name}": ["required"] for name in missing}
        )
    return _VAR.sub(lambda m: str(values[m.group(1)]), text)


def default_key(template_key: str, to: str, related: models.Model | None) -> str:
    """같은 (템플릿·수신자·대상)은 한 번만(spec/modules/notify.md 「채널별 정책」)."""
    label = "" if related is None else f"{related._meta.label_lower}:{related.pk}"
    raw = f"{template_key}|{to}|{label}"
    return raw if len(raw) <= 200 else "sha256:" + hashlib.sha256(raw.encode()).hexdigest()


def find_template(key: str) -> Template:
    found = Template.objects.filter(key=key).first()
    if found is None:
        raise NotFound(f"알림 템플릿이 없다: {key}")
    return found


def text_channel(body: str) -> str:
    """SMS 인지 LMS 인지(EUC-KR 90바이트). 표현 불가·2,000바이트 초과는 거부."""
    return ChannelKind.SMS if text_kind(body) == "sms" else ChannelKind.LMS


def _notify_settings() -> Mapping[str, object]:
    return cast(Mapping[str, object], kit_settings().get("NOTIFY", {}))


def accept_kinds(channel: str) -> frozenset[str]:
    """채널 정책 `NOTIFY.ACCEPT_KINDS` — 채널별 값 → `"*"` 값 → 기본 `["mobile"]`(M0.2 ⑥)."""
    policy = cast(Mapping[str, list[str]], _notify_settings().get("ACCEPT_KINDS", {}))
    return frozenset(policy.get(channel, policy.get("*", ["mobile"])))


def phone_for(channel: str, to: str) -> phone.PhoneNumber:
    """전화 채널의 받는이 — 읽고 채널 정책으로 거른다. 틀리면 `InvalidPhone`(쓰기 전)."""
    number = phone.read(to)
    if number.accept_kind not in accept_kinds(channel):
        raise phone.InvalidPhone(
            "not_mobile", f"{channel} 채널이 받지 않는 번호다", kind=number.accept_kind
        )
    return number


def opted_out(*recipients: str) -> bool:
    """수신 거부 대조 — `canonical` + 원문(못 읽는 옛 거부는 원문으로 남아 있다, M0.2 ⑥).

    채널과 무관하다 — 거부 한 행이 그 테넌트의 모든 광고 채널을 막는다.
    """
    keys = {r for r in recipients if r} | {opt_out_key(r) for r in recipients if r}
    return OptOut.objects.filter(recipient__in=keys).exists()


def opt_out(recipient: str) -> OptOut:
    """수신 거부 쓰기 입구. 번호는 `canonical`(같은 번호의 다른 모양이 이미 있으면 그 행).

    이메일(`@`)은 원문 그대로. 번호로 못 읽으면 `InvalidPhone`(`invalid_phone`) — 행을 쓰지 않는다.
    """
    key = recipient.strip() if "@" in recipient else phone.read(recipient).canonical
    row, _ = OptOut.objects.get_or_create(recipient=key)
    return row


def _ad_policy(
    template: Template, to: tuple[str, ...], body: str, due: datetime, consent: bool
) -> str:
    """광고성: 수신 동의·밤 21시~8시 차단·수신 거부 목록·「(광고)」 머리말·거부 방법 문구."""
    if not consent:
        raise InvalidArgs("광고성 발송은 수신 동의가 필요하다", fields={"consent": ["required"]})
    hour = timezone.localtime(due).hour
    if hour >= 21 or hour < 8:
        raise InvalidArgs("광고성 발송은 21시~8시에 보낼 수 없다", fields={"due_at": ["ad_night"]})
    if opted_out(*to):
        raise InvalidArgs("수신 거부한 받는이다", fields={"to": ["opted_out"]})
    opt_out = str(_notify_settings().get("AD_OPT_OUT", ""))
    if not opt_out:
        raise InvalidArgs("수신 거부 방법(NOTIFY.AD_OPT_OUT)이 없다", fields={"body": ["opt_out"]})
    return f"(광고){body}\n{opt_out}"


def send(
    template_key: str,
    *,
    to: str,
    vars: Mapping[str, object] | None = None,
    due_at: datetime | None = None,
    related: models.Model | None = None,
    idempotency_key: str | None = None,
    consent: bool = False,
) -> Message:
    """알림 한 건. 같은 멱등 키가 이미 있으면 그 `Message` 를 돌려준다(중복 0).

    채널 정책은 쌓기 전에 검사한다 — 거부되면 행을 쓰지 않는다.
    """
    values = dict(vars or {})
    template = find_template(template_key)
    number = phone.read(to) if template.channel in PHONE_CHANNELS else None
    recipient = to if number is None else number.canonical
    key = idempotency_key or default_key(template_key, recipient, related)
    alias = None if idempotency_key else key  # 정규 별칭 — 기본 키로 만든 행만(M0.2 ⑥)
    subject = render(template.subject, values)
    body = render(template.body, values)
    at = now()
    due = due_at or at
    channel: str = template.channel
    if channel == ChannelKind.ALIMTALK:
        if template.kakao_status != Template.KakaoStatus.APPROVED:
            raise InvalidArgs(
                "승인된 알림톡 템플릿이 아니다", fields={"template": ["not_approved"]}
            )
    else:
        if template.purpose == Template.Purpose.AD:
            body = _ad_policy(template, (to, recipient), body, due, consent)
        if channel in (ChannelKind.SMS, ChannelKind.LMS):
            channel = text_channel(body)
    if number is not None:
        phone_for(channel, recipient)
    same = Q(idempotency_key=key) | Q(default_alias=key) if alias else Q(idempotency_key=key)
    with transaction.atomic():
        existing = Message.objects.filter(same).first()
        if existing is not None:
            return existing
        message = Message(
            recipient=recipient,
            channel=channel,
            template=template,
            vars={k: str(v) for k, v in values.items()},
            subject=subject,
            body=body,
            due_at=due,
            idempotency_key=key,
            default_alias=alias,
            related_type="" if related is None else related._meta.label_lower,
            related_id="" if related is None else str(related.pk),
        )
        try:
            with transaction.atomic():
                return queue_message(message, at)
        except IntegrityError:
            # 잠금 읽기 — REPEATABLE READ 의 옛 스냅숏이 아니라 방금 커밋된 승자의 행을 읽는다
            return Message.objects.select_for_update().filter(same).get()


def queue_message(message: Message, at: datetime) -> Message:
    """`Message` 와 Outbox 행을 같은 트랜잭션에 쓴다.

    전화 채널은 받는이를 읽어 `canonical` 로 바꾸고 채널 정책을 다시 대조한다(대체 발송 포함).
    거부면 `InvalidPhone` 이고 아무것도 쓰지 않는다.
    """
    if message.channel in PHONE_CHANNELS:
        message.recipient = phone_for(message.channel, message.recipient).canonical
    message.created_at = at
    if message.due_at is None:
        message.due_at = at
    message.save(force_insert=True)
    outbox.enqueue(
        TOPIC,
        {"message_id": message.pk},
        idempotency_key=f"message:{message.pk}",
        due_at=message.due_at,
    )
    return message


class MessageNotQueued(Conflict):
    """이미 보내기 시작한 메시지는 취소·변경할 수 없다."""

    code = "message_not_queued"
    status = 409


def _queued_row(message: Message) -> Outbox:
    """`queued` 이고 워커가 아직 집지 않은 Outbox 행(잠금). 아니면 `MessageNotQueued`."""
    row = (
        Outbox.objects.select_for_update()
        .filter(topic=TOPIC, idempotency_key=f"message:{message.pk}")
        .first()
    )
    message.refresh_from_db(fields=["status"])
    if row is None or row.status != Outbox.Status.PENDING or message.status != "queued":
        raise MessageNotQueued("이미 보내기 시작했다")
    return row


def cancel(message: Message) -> Message:
    with transaction.atomic():
        row = _queued_row(message)
        fields: dict[str, Any] = {"finished_at": now(), "last_error": "cancelled"}
        outbox.OUTBOX.transition_or_raise(Outbox.objects, row.pk, "cancel", **fields)
        outbox.OUTBOX.mirror(row, "cancel", **fields)
        message.status = Message.Status.CANCELLED
        message.save(update_fields=["status"])
    return message


def reschedule(message: Message, due_at: datetime) -> Message:
    with transaction.atomic():
        row = _queued_row(message)
        row.due_at = due_at
        row.save(update_fields=["due_at"])
        message.due_at = due_at
        message.save(update_fields=["due_at"])
    return message
