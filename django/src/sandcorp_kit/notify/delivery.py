"""Outbox topic `notify.send` 처리기 — `Message` 하나를 채널로 보낸다."""

from __future__ import annotations

from django.db import transaction

from sandcorp_kit.core import outbox
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.models import Outbox
from sandcorp_kit.core.scoped import get_scoped
from sandcorp_kit.notify import signals
from sandcorp_kit.notify.channels import PermanentError, SendResult, TemporaryError, channel_for
from sandcorp_kit.notify.models import Message

TOPIC = "notify.send"

_FINAL = (Message.Status.ACCEPTED, Message.Status.DELIVERED)


def _message(row: Outbox) -> Message:
    return get_scoped(Message, int(str(row.payload["message_id"])))


def _accept(message: Message, result: SendResult) -> None:
    with transaction.atomic():
        message.status = Message.Status.ACCEPTED
        message.provider_id = result.provider_id
        message.accepted_at = now()
        message.error = ""
        message.save(update_fields=["status", "provider_id", "accepted_at", "error"])
        signals.message_sent.send(sender=Message, message=message)


def _fail(message: Message, status: str, error: str) -> None:
    with transaction.atomic():
        message.status = status
        message.error = error[:2000]
        message.save(update_fields=["status", "error"])
        if status == Message.Status.FAILED:
            signals.message_failed.send(sender=Message, message=message, error=error)


class SendHandler:
    def send(self, row: Outbox) -> None:
        message = _message(row)
        if message.status not in (Message.Status.QUEUED, Message.Status.SENDING):
            return  # 취소됐거나 이미 끝남 — 할 일 없음
        message.status = Message.Status.SENDING
        message.attempts += 1
        message.save(update_fields=["status", "attempts"])
        try:
            result = channel_for(message.channel).send(message)
        except TemporaryError as error:
            message.status = Message.Status.QUEUED
            message.error = str(error)[:2000]
            message.save(update_fields=["status", "error"])
            raise outbox.Retry(str(error)) from error
        except PermanentError as error:
            _fail(message, Message.Status.FAILED, str(error))
            raise outbox.GiveUp(str(error)) from error
        _accept(message, result)

    def lookup(self, row: Outbox) -> outbox.Seen:
        message = _message(row)
        if message.status in _FINAL or message.status == Message.Status.CANCELLED:
            return outbox.Seen.DONE
        channel = channel_for(message.channel)
        if not channel.can_lookup:
            return outbox.Seen.UNKNOWN
        found = channel.lookup(message.idempotency_key)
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
