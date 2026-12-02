"""가짜 PG — 시험·데모용(원칙 「외부 연동마다 가짜」).

주문은 프로세스 메모리 `PG`(계정 ID, 주문 id)에 둔다 — 경계가 해석마다 새로 만든 인스턴스끼리도 같은
PG 를 본다. 시험 고리:

- `PG.pay(account, order_id, …)` — 고객이 결제창에서 결제했다(키트 승인 요청 없이 PG 상태가 바뀜).
- `PG.set_status(…)` — 대행사 쪽에서 상태를 바꾼다(관리자 취소·만료).
- `PG.fail(op, mode)` — 다음 `op`(confirm·cancel·fetch) 호출 하나를 망가뜨린다. 모드: `transient`
  (요청 전 실패), `uncertain`(효과 없이 응답 없음), `lost`(효과는 났는데 응답을 잃음),
  `reject:<코드>`.
- `PG.before_fetch` — 재조회 직전 부르는 고리(저장 경합 시험에서 다른 쪽 저장을 끼워 넣는다).
- `PG.calls` — (op, 주문 id) 호출 기록. 취소 효과는 `PG.cancel_effects` 에 센다.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, ClassVar

from sandcorp_kit.core.clock import now
from sandcorp_kit.core.effects import guard_effect
from sandcorp_kit.core.errors import Transient
from sandcorp_kit.core.ext import AccountRef, Adapter
from sandcorp_kit.payments.errors import (
    GatewayRejected,
    PaymentMismatch,
    Uncertain,
    WebhookRejected,
)
from sandcorp_kit.payments.gateway import (
    MANUAL_CONFIRM,
    PARTIAL_CANCEL,
    VIRTUAL_ACCOUNT,
    CheckoutParams,
    PgCancel,
    PgSnapshot,
    WebhookEvent,
    WebhookRequest,
)

if TYPE_CHECKING:
    from sandcorp_kit.payments.models import Payment

FAKE_ACCOUNT = AccountRef("payments.gateway", "fake", "default", "default")
STORE = "fake-store"
SIGNATURE_HEADER = "x-fake-signature"


@dataclass(slots=True)
class FakeOrder:
    payment_id: str
    amount: int
    status: str  # Payment.Status 값(정규화된)
    pg_tid: str
    currency: str = "KRW"
    method: str = "card"
    paid_at: datetime | None = None
    cancels: list[PgCancel] = field(default_factory=list)
    idempotent: dict[str, str] = field(default_factory=dict)  # 멱등 키 → 취소 id


class FakePg:
    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.orders: dict[tuple[str, str], FakeOrder] = {}
        self.calls: list[tuple[str, str]] = []
        self.cancel_effects = 0
        self.failures: dict[str, list[str]] = {}
        self.before_fetch: Callable[[str], None] | None = None
        self._seq = 0

    # --- 시험 고리 ---

    def fail(self, op: str, mode: str) -> None:
        self.failures.setdefault(op, []).append(mode)

    def pay(
        self, order_id: str, amount: int, *, account: str = "default", status: str = "paid"
    ) -> FakeOrder:
        """고객이 결제했다(키트 승인 없이 PG 에 결제가 생겼다)."""
        order = FakeOrder(order_id, amount, status, f"fake_tid_{self._next()}", paid_at=now())
        self.orders[(account, order_id)] = order
        return order

    def set_status(self, order_id: str, status: str, *, account: str = "default") -> None:
        order: FakeOrder = self.orders[(account, order_id)]
        order.status = status

    def get(self, order_id: str, *, account: str = "default") -> FakeOrder:
        return self.orders[(account, order_id)]

    def _next(self) -> int:
        self._seq += 1
        return self._seq

    def take(self, op: str) -> str | None:
        queue = self.failures.get(op)
        return queue.pop(0) if queue else None


PG = FakePg()


def _snapshot(order: FakeOrder) -> PgSnapshot:
    return PgSnapshot(
        status=order.status,
        payment_id=order.payment_id,
        store_id=STORE,
        pg_tid=order.pg_tid,
        amount=order.amount,
        currency=order.currency,
        method=order.method,
        paid_at=order.paid_at,
        receipt_url=f"https://receipt.example.com/{order.pg_tid}",
        cancels=tuple(order.cancels),
        raw={"status": order.status, "method": order.method, "totalAmount": order.amount},
        provider_status=order.status,
    )


class FakeGateway(Adapter):
    name: ClassVar[str] = "fake"
    fake: ClassVar[bool] = True
    capabilities: ClassVar[frozenset[str]] = frozenset(
        {MANUAL_CONFIRM, PARTIAL_CANCEL, VIRTUAL_ACCOUNT}
    )

    def __init__(
        self, options: Mapping[str, object] | None = None, *, account: AccountRef = FAKE_ACCOUNT
    ) -> None:
        super().__init__(options or {}, account=account)

    def _key(self, order_id: str) -> tuple[str, str]:
        return (self.account.id, order_id)

    def _inject(self, op: str, order_id: str) -> str | None:
        """망가뜨릴 호출이면 요청 전 갈래를 올리고, `lost` 면 효과 뒤에 올릴 표지를 돌려준다."""
        guard_effect("결제 대행사 호출")
        PG.calls.append((op, order_id))
        mode = PG.take(op)
        if mode is None:
            return None
        if mode == "transient":
            raise Transient("가짜 PG: 연결 실패")
        if mode == "uncertain":
            raise Uncertain("가짜 PG: 응답 없음")
        if mode.startswith("reject:"):
            raise GatewayRejected(mode.partition(":")[2])
        return mode  # lost

    def prepare(self, payment: Payment) -> CheckoutParams:
        return CheckoutParams(
            payment_id=payment.pk,
            amount=payment.amount,
            currency=payment.currency,
            name=payment.name,
            store_id=STORE,
            client_key="fake-client-key",
        )

    def complete(self, payment: Payment, client_result: Mapping[str, str]) -> PgSnapshot:
        reasons = []
        if client_result.get("orderId") != payment.pk:
            reasons.append("payment_id")
        if client_result.get("amount") != str(payment.amount):
            reasons.append("amount")
        if reasons:
            raise PaymentMismatch(
                "클라이언트 결과가 결제와 맞지 않는다", extra={"reasons": ",".join(reasons)}
            )
        return self._confirm(payment)

    def confirm_manual(self, payment: Payment, payment_token: str) -> PgSnapshot:
        return self._confirm(payment)

    def _confirm(self, payment: Payment) -> PgSnapshot:
        lost = self._inject("confirm", payment.pk)
        existing = PG.orders.get(self._key(payment.pk))
        if existing is not None and existing.status != "pending":
            raise GatewayRejected("ALREADY_PROCESSED_PAYMENT")
        order = PG.pay(payment.pk, payment.amount, account=self.account.id)
        if lost:
            raise Uncertain("가짜 PG: 응답을 잃음")
        return _snapshot(order)

    def cancel(
        self, payment: Payment, amount: int, reason: str, idempotency_key: str
    ) -> PgSnapshot:
        lost = self._inject("cancel", payment.pk)
        order: FakeOrder | None = PG.orders.get(self._key(payment.pk))
        if order is None:
            raise GatewayRejected("NOT_FOUND_PAYMENT")
        if idempotency_key not in order.idempotent:
            if order.status == "cancelled":
                raise GatewayRejected("ALREADY_CANCELED_PAYMENT")
            if amount > order.amount - sum(c.amount for c in order.cancels):
                raise GatewayRejected("EXCEED_CANCEL_AMOUNT")
            cancel_id = f"fake_cancel_{PG._next()}"
            order.cancels.append(PgCancel(cancel_id, amount, reason, now()))
            order.idempotent[idempotency_key] = cancel_id
            whole = sum(c.amount for c in order.cancels) == order.amount
            order.status = "cancelled" if whole else "partial_cancelled"
            PG.cancel_effects += 1
        if lost:
            raise Uncertain("가짜 PG: 응답을 잃음")
        return _snapshot(order)

    def fetch(self, payment: Payment) -> PgSnapshot:
        if PG.before_fetch is not None:
            PG.before_fetch(payment.pk)
        self._inject("fetch", payment.pk)
        order = PG.orders.get(self._key(payment.pk))
        if order is None:
            raise GatewayRejected("NOT_FOUND_PAYMENT")
        return _snapshot(order)

    def verify_webhook(self, request: WebhookRequest) -> WebhookEvent:
        secret = self.option("WEBHOOK_SECRET")
        if secret:
            given = request.headers.get(SIGNATURE_HEADER, "")
            expected = hmac.new(secret.encode(), request.body, hashlib.sha256).hexdigest()
            if not given:
                raise WebhookRejected("signature_missing")
            if not hmac.compare_digest(given, expected):
                raise WebhookRejected("signature_invalid")
        try:
            body = json.loads(request.body)
        except ValueError:
            body = None
        if not isinstance(body, dict) or not isinstance(body.get("data"), dict):
            raise WebhookRejected("malformed")
        event_id = body.get("eventId")
        return WebhookEvent(
            kind=str(body.get("eventType", "")),
            payment_id=str(body["data"].get("orderId", "")),
            event_id=str(event_id) if isinstance(event_id, str) and event_id else None,
        )
