"""채널 어댑터(spec/modules/notify.md 「Channel」).

설정 `SANDCORP_KIT["NOTIFY"]["CHANNELS"]` 은 채널 종류(`email`·`sms`·`lms`·`alimtalk`)
→ 인자 없이 만들 수 있는 어댑터 클래스 경로. 시험은 `use_channels({...})` 로 바꾼다.
"""

from __future__ import annotations

import hashlib
import smtplib
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, ClassVar, Protocol, cast

from django.conf import settings
from django.core.mail import EmailMessage
from django.utils.module_loading import import_string

from sandcorp_kit.core import phone
from sandcorp_kit.core.conf import kit_settings
from sandcorp_kit.core.effects import guard_effect
from sandcorp_kit.core.errors import Rejected, Transient

if TYPE_CHECKING:
    from sandcorp_kit.notify.models import Message

_SOLAPI = "sandcorp_kit.notify.solapi.SolapiChannel"
DEFAULT_CHANNELS: Mapping[str, str] = {
    "email": "sandcorp_kit.notify.channels.SmtpChannel",
    "sms": _SOLAPI,
    "lms": _SOLAPI,
    "alimtalk": _SOLAPI,
}


class Delivery(StrEnum):
    """`status(provider_id)` 결과."""

    PENDING = "pending"  # 아직 최종 아님
    DELIVERED = "delivered"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class SendResult:
    provider_id: str
    accepted: bool = True


class Channel(Protocol):
    # 참이면 `lookup` 으로 앞 시도가 닿았는지 알 수 있다. 거짓이면 다시 집힌 행은 unknown.
    can_lookup: ClassVar[bool]
    # 참이면 접수 뒤 `status` 로 최종 전달을 확인한다(Outbox 지연 조회·결과 웹훅).
    tracks_delivery: ClassVar[bool]

    def send(self, message: Message) -> SendResult: ...

    def lookup(self, idempotency_key: str) -> SendResult | None: ...

    def status(self, provider_id: str) -> Delivery: ...


_overrides: list[Mapping[str, Channel]] = []


def channel_paths() -> dict[str, str]:
    """채널 종류 → 어댑터 클래스 경로(기본 + `SANDCORP_KIT["NOTIFY"]["CHANNELS"]`)."""
    notify = cast(Mapping[str, object], kit_settings().get("NOTIFY", {}))
    return {**DEFAULT_CHANNELS, **cast(Mapping[str, str], notify.get("CHANNELS", {}))}


def channel_for(kind: str) -> Channel:
    guard_effect("channel_for")
    for override in reversed(_overrides):
        if kind in override:
            return override[kind]
    paths = channel_paths()
    if kind not in paths:
        raise LookupError(f"알림 채널이 설정되지 않았다: {kind}")
    return cast(Channel, import_string(paths[kind])())


def address(message: Message) -> str:
    """대행사에 넘기는 받는이 — 전화 채널은 `national()`(M0.2 ⑥), 그 밖은 저장 값 그대로."""
    if message.channel not in ("sms", "lms", "alimtalk"):
        return message.recipient
    return phone.read(message.recipient).national()


@contextmanager
def use_channels(channels: Mapping[str, Channel]) -> Iterator[Mapping[str, Channel]]:
    _overrides.append(channels)
    try:
        yield channels
    finally:
        _overrides.remove(channels)


@dataclass(slots=True)
class Sent:
    channel: str
    recipient: str
    subject: str
    body: str
    idempotency_key: str
    provider_id: str


class SimulatedCrash(BaseException):
    """`FakeChannel(crash_after_send=…)`: 보낸 뒤 완료 기록 전에 프로세스가 죽는 흉내."""


@dataclass(slots=True)
class FakeChannel:
    """시험·데모용. 보낸 것을 `sent` 에 쌓고, 멱등 키로 다시 조회할 수 있다.

    `fail` 에 넣은 오류를 차례로 하나씩 던진다(보내지 않음). `crash_after_send` 가 n 이면
    n 번째 발송을 기록한 뒤 `SimulatedCrash` 를 던진다.
    """

    can_lookup: ClassVar[bool] = True
    tracks_delivery: ClassVar[bool] = True
    sent: list[Sent] = field(default_factory=list)
    fail: list[Exception] = field(default_factory=list)
    crash_after_send: int = 0
    # provider_id → 최종 결과. 없으면 아직 `pending`(대행사 리포트 대기).
    results: dict[str, Delivery] = field(default_factory=dict)
    status_calls: list[str] = field(default_factory=list)

    def send(self, message: Message) -> SendResult:
        guard_effect("채널 send")
        if self.fail:
            raise self.fail.pop(0)
        provider_id = f"fake-{len(self.sent) + 1}"
        self.sent.append(
            Sent(
                message.channel,
                address(message),
                message.subject,
                message.body,
                message.idempotency_key,
                provider_id,
            )
        )
        if self.crash_after_send == len(self.sent):
            raise SimulatedCrash
        return SendResult(provider_id)

    def status(self, provider_id: str) -> Delivery:
        self.status_calls.append(provider_id)
        return self.results.get(provider_id, Delivery.PENDING)

    def lookup(self, idempotency_key: str) -> SendResult | None:
        for item in self.sent:
            if item.idempotency_key == idempotency_key:
                return SendResult(item.provider_id)
        return None


def message_id(idempotency_key: str) -> str:
    """메일 `Message-ID`. 같은 멱등 키면 같은 값 — 받는 쪽이 중복을 알아볼 수 있다."""
    digest = hashlib.sha256(idempotency_key.encode()).hexdigest()[:32]
    domain = str(settings.DEFAULT_FROM_EMAIL).rpartition("@")[2] or "localhost"
    return f"<{digest}@{domain}>"


class SmtpChannel:
    """Django 메일 설정(5.2–6.0 `EMAIL_BACKEND`, 6.1 `MAILERS`)으로 보낸다.

    SMTP 는 보낸 메일을 다시 조회할 수 없다(`can_lookup=False`). 같은 멱등 키는 같은
    `Message-ID` 로 나간다.
    """

    can_lookup: ClassVar[bool] = False
    tracks_delivery: ClassVar[bool] = False

    def send(self, message: Message) -> SendResult:
        guard_effect("채널 send")
        mid = message_id(message.idempotency_key)
        email = EmailMessage(
            subject=message.subject,
            body=message.body,
            to=[message.recipient],
            headers={"Message-ID": mid},
        )
        try:
            email.send(fail_silently=False)
        except smtplib.SMTPResponseException as error:
            raise _by_code(error.smtp_code, str(error)) from error
        except smtplib.SMTPRecipientsRefused as error:
            codes = [code for code, _ in error.recipients.values()]
            temporary = bool(codes) and all(400 <= c < 500 for c in codes)
            raise (Transient if temporary else Rejected)(str(error)) from error
        except (smtplib.SMTPException, OSError) as error:
            # 연결 끊김·시간 초과 등 — 서버가 받았다는 응답이 없었다.
            raise Transient(f"{type(error).__name__}: {error}") from error
        return SendResult(mid)

    def lookup(self, idempotency_key: str) -> SendResult | None:
        raise NotImplementedError("SMTP 는 재조회할 수 없다")

    def status(self, provider_id: str) -> Delivery:
        raise NotImplementedError("SMTP 는 전달 결과를 알 수 없다")


def _by_code(code: int, text: str) -> Exception:
    return Transient(text) if 400 <= code < 500 else Rejected(text)
