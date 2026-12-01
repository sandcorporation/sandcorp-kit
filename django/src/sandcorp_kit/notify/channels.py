"""알림 채널 인터페이스(spec/modules/notify.md 「Channel」).

어댑터는 Slot `notify.channel`(`notify/slots.py`) 뒤에 있다 — 해석은 `channel.resolve(kind)`,
시험은 `channel.override({kind: 인스턴스})`. 어댑터: `smtp.SmtpChannel`·`solapi.SolapiChannel`·
`fake.FakeChannel`.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Protocol

from sandcorp_kit.core import phone

if TYPE_CHECKING:
    from sandcorp_kit.notify.models import Message

# 능력(Slot `capabilities`): 참이면 `lookup` 으로 앞 시도가 닿았는지 알 수 있다(없으면 다시 집힌
# 행은 unknown). `tracks_delivery` 면 접수 뒤 `status` 로 최종 전달을 확인한다.
LOOKUP = "lookup"
TRACKS_DELIVERY = "tracks_delivery"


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
    def send(self, message: Message) -> SendResult: ...

    def lookup(self, idempotency_key: str) -> SendResult | None: ...

    def status(self, provider_id: str) -> Delivery: ...


def address(message: Message) -> str:
    """대행사에 넘기는 받는이 — 전화 채널은 `national()`(M0.2 ⑥), 그 밖은 저장 값 그대로."""
    if message.channel not in ("sms", "lms", "alimtalk"):
        return message.recipient
    return phone.read(message.recipient).national()
