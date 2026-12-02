"""`Gateway` — 결제 대행사(PG) 어댑터 인터페이스와 값 객체(spec/modules/payments.md).

어댑터는 PG 와 말하고 결과를 `PgSnapshot` 으로 **정규화**해 돌려줄 뿐이다. 상태를 저장하고 결속을
검사하는 것은 `service` 다 — 어댑터가 `Payment` 를 고치지 않는다. 호출은 모두 `core.outbound` 관문.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from sandcorp_kit.payments.models import Payment

# 능력(slot `payments.gateway` 의 닫힌 집합)
MANUAL_CONFIRM = "manual_confirm"
PARTIAL_CANCEL = "partial_cancel"
VIRTUAL_ACCOUNT = "virtual_account"

JSON = None | bool | int | float | str | list["JSON"] | dict[str, "JSON"]


@dataclass(frozen=True, slots=True)
class CheckoutParams:
    """클라이언트가 결제창을 여는 데 쓰는 값 — 금액은 서버가 정했다."""

    payment_id: str
    amount: int
    currency: str
    name: str
    store_id: str
    client_key: str  # 공개 키(비밀 아님)


@dataclass(frozen=True, slots=True)
class PgCancel:
    id: str  # PG 취소 거래 id
    amount: int
    reason: str = ""
    at: datetime | None = None


@dataclass(frozen=True, slots=True)
class PgSnapshot:
    """PG 가 지금 말하는 결제 하나. `status` 는 키트 `Payment.Status` 값으로 옮긴 것이다.
    `raw` 는 마스킹된 일부(`mask.py` — 카드 번호·비밀 없음)."""

    status: str
    payment_id: str  # 키트가 PG 에 준 주문 id(= Payment.id)
    store_id: str
    pg_tid: str
    amount: int
    currency: str
    method: str = ""
    paid_at: datetime | None = None
    receipt_url: str = ""
    cancels: tuple[PgCancel, ...] = ()
    raw: Mapping[str, JSON] = field(default_factory=dict)
    provider_status: str = ""

    @property
    def cancelled(self) -> int:
        return sum(c.amount for c in self.cancels)


PaymentResult = PgSnapshot  # 명세 이름 — 결제 결과 확인의 결과도 같은 모양


@dataclass(frozen=True, slots=True)
class WebhookRequest:
    """받은 웹훅 — 서명은 **원본 바이트**로 본다."""

    headers: Mapping[str, str]  # 이름은 소문자
    body: bytes


@dataclass(frozen=True, slots=True)
class WebhookEvent:
    """검증된 웹훅이 가리키는 것. 내용(상태·금액)은 믿지 않는다 — `fetch` 재조회 결과만 반영한다.
    `event_id` 는 PG 가 재전송에도 같게 주는 안정 id(없으면 None — 매번 재조회)."""

    kind: str
    payment_id: str
    event_id: str | None = None
    pg_tid: str = ""


class Gateway(Protocol):
    """Slot `payments.gateway` 의 인터페이스. 키는 PG 이름(`toss`·`portone`)."""

    def prepare(self, payment: Payment) -> CheckoutParams: ...

    def complete(self, payment: Payment, client_result: Mapping[str, str]) -> PgSnapshot: ...

    def confirm_manual(self, payment: Payment, payment_token: str) -> PgSnapshot: ...

    def cancel(
        self, payment: Payment, amount: int, reason: str, idempotency_key: str
    ) -> PgSnapshot: ...

    def verify_webhook(self, request: WebhookRequest) -> WebhookEvent: ...

    def fetch(self, payment: Payment) -> PgSnapshot: ...
