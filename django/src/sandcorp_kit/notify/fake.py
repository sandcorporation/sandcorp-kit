"""fake 채널 어댑터 — 시험·데모용(원칙 「외부 연동마다 가짜」)."""

from __future__ import annotations

from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, ClassVar

from sandcorp_kit.core.effects import guard_effect
from sandcorp_kit.core.ext import AccountRef, Adapter
from sandcorp_kit.core.ids import new_ulid
from sandcorp_kit.notify.channels import LOOKUP, TRACKS_DELIVERY, Delivery, SendResult, address

if TYPE_CHECKING:
    from sandcorp_kit.notify.models import Message

FAKE_ACCOUNT = AccountRef("notify.channel", "fake", "default", "default")


@dataclass(slots=True)
class Sent:
    channel: str
    recipient: str
    subject: str
    body: str
    idempotency_key: str
    provider_id: str
    account_id: str = "default"


# 경계가 만든 인스턴스(해석마다 새로)까지 모든 fake 발송 — 계정 ID 를 남긴다(데모·시험이 읽는다).
JOURNAL: deque[Sent] = deque(maxlen=1000)


class SimulatedCrash(BaseException):
    """`FakeChannel(crash_after_send=…)`: 보낸 뒤 완료 기록 전에 프로세스가 죽는 흉내."""


class FakeChannel(Adapter):
    """보낸 것을 `sent` 에 쌓고, 멱등 키로 다시 조회할 수 있다.

    `fail` 에 넣은 오류를 차례로 하나씩 던진다(보내지 않음). `crash_after_send` 가 n 이면
    n 번째 발송을 기록한 뒤 `SimulatedCrash` 를 던진다. `results` 는 provider_id → 최종 결과
    (없으면 아직 `pending` — 대행사 리포트 대기). 시험은 `FakeChannel(fail=[…])` 처럼 옵션 없이
    만들어 `channel.override` 로 넣는다.
    """

    name: ClassVar[str] = "fake"
    fake: ClassVar[bool] = True
    capabilities: ClassVar[frozenset[str]] = frozenset({LOOKUP, TRACKS_DELIVERY})

    def __init__(
        self,
        options: Mapping[str, object] | None = None,
        *,
        account: AccountRef = FAKE_ACCOUNT,
        fail: list[Exception] | None = None,
        crash_after_send: int = 0,
        results: dict[str, Delivery] | None = None,
    ) -> None:
        super().__init__(options or {}, account=account)
        # 시험이 직접 만든 인스턴스는 `fake-1`… 차례 번호, 경계가 만든 인스턴스(해석마다 새로)는
        # 바깥 id 가 겹치지 않게 ULID.
        self._numbered = options is None
        self.sent: list[Sent] = []
        self.fail: list[Exception] = list(fail or [])
        self.crash_after_send = crash_after_send
        self.results: dict[str, Delivery] = dict(results or {})
        self.status_calls: list[str] = []

    def send(self, message: Message) -> SendResult:
        guard_effect("채널 send")
        if self.fail:
            raise self.fail.pop(0)
        provider_id = f"fake-{len(self.sent) + 1}" if self._numbered else f"fake-{new_ulid()}"
        item = Sent(
            message.channel,
            address(message),
            message.subject,
            message.body,
            message.idempotency_key,
            provider_id,
            self.account.id,
        )
        self.sent.append(item)
        JOURNAL.append(item)
        if self.crash_after_send == len(self.sent):
            raise SimulatedCrash
        return SendResult(provider_id)

    def status(self, provider_id: str) -> Delivery:
        self.status_calls.append(provider_id)
        return self.results.get(provider_id, Delivery.PENDING)

    def lookup(self, idempotency_key: str) -> SendResult | None:
        mine = (
            self.sent if self._numbered else [j for j in JOURNAL if j.account_id == self.account.id]
        )
        for item in mine:
            if item.idempotency_key == idempotency_key:
                return SendResult(item.provider_id)
        return None
