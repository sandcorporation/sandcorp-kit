"""가짜 포트원 V2 서버 — 관문 `FakeNetwork` 위에서 결제 상태를 들고 조회·취소·승인에 답한다.

문서 예시 고정본(`spec/vectors/payments/recorded/portone/payment_paid.json`)을 틀로 쓴다.
`PortoneServer.watch(결제 id)` 로 그 결제의 주소(조회·취소·승인)를 열고 `pay(…)` 로 결제를 만든다.
결제를 안 만든 id 의 조회는 404 `PAYMENT_NOT_FOUND`. 시험 고리:

- `lose_next("cancel")` — 다음 취소는 PG 에서 **이뤄지고** 응답만 끊긴다.
- `calls` — (op, 결제 id) 호출 기록, `cancels(id)` — 이뤄진 취소 횟수.
"""

from __future__ import annotations

import copy
import json
from collections.abc import Callable
from datetime import UTC, datetime

from sandcorp_kit.core.outbound import Network
from sandcorp_kit.core.outbound.testing import FakeNetwork, FakeReply
from sandcorp_kit.core.outbound.wire import Request
from tests.vectors import VECTORS

HOST = "api.portone.io"
PUBLIC_IP = "93.184.215.14"
STORE = "store-test-0001"
TEMPLATE = VECTORS / "payments" / "recorded" / "portone" / "payment_paid.json"
WHEN = datetime(2026, 3, 3, 2, 0, 0, tzinfo=UTC).isoformat().replace("+00:00", ".000Z")


def _json(status: int, body: object) -> FakeReply:
    return FakeReply(status, {"Content-Type": "application/json"}, json.dumps(body).encode())


class PortoneServer:
    def __init__(self) -> None:
        self.net = FakeNetwork({HOST: [PUBLIC_IP]})
        self.payments: dict[str, dict[str, object]] = {}
        self.calls: list[tuple[str, str]] = []
        self._lose: list[str] = []

    @property
    def network(self) -> Network:
        return self.net.network

    # --- 준비 ---

    def watch(self, payment_id: str) -> None:
        """이 결제의 조회·취소·승인 주소를 연다."""
        base = f"https://{HOST}/payments/{payment_id}"
        handlers: dict[str, Callable[[Request], FakeReply]] = {
            base: lambda r: self._lookup(payment_id),
            f"{base}/cancel": lambda r: self._cancel(payment_id, r),
            f"{base}/confirm": lambda r: self._confirm(payment_id, r),
        }
        for url, handler in handlers.items():
            self.net.route(url, handler)

    def pay(
        self,
        payment_id: str,
        amount: int,
        *,
        status: str = "PAID",
        store: str = STORE,
        tx: str = "tx-0001",
    ) -> None:
        body = json.loads(TEMPLATE.read_text())
        body.update(
            id=payment_id,
            status=status,
            storeId=store,
            transactionId=tx,
            amount={**body["amount"], "total": amount, "paid": amount, "cancelled": 0},
        )
        self.payments[payment_id] = body

    def set_status(self, payment_id: str, status: str) -> None:
        self.payments[payment_id]["status"] = status

    def set_total(self, payment_id: str, total: int, *, cancelled: int | None = None) -> None:
        """PG 가 말하는 금액(조작·불일치 시험) — `cancelled` 를 주면 취소 합도 바꾼다."""
        amount = self.payments[payment_id]["amount"]
        assert isinstance(amount, dict)
        amount["total"] = total
        if cancelled is not None:
            amount["cancelled"] = cancelled

    def set_field(self, payment_id: str, name: str, value: object) -> None:
        self.payments[payment_id][name] = value

    def lose_next(self, op: str) -> None:
        self._lose.append(op)

    def cancels(self, payment_id: str) -> int:
        found = self.payments[payment_id].get("cancels")
        return len(found) if isinstance(found, list) else 0

    def fetches(self) -> int:
        return len([1 for op, _ in self.calls if op == "fetch"])

    # --- 응답 ---

    def _reply(self, op: str, reply: FakeReply) -> FakeReply:
        if op in self._lose:
            self._lose.remove(op)
            return FakeReply(fail="body")  # 효과는 났고 응답만 끊긴다
        return reply

    def _lookup(self, payment_id: str) -> FakeReply:
        self.calls.append(("fetch", payment_id))
        found = self.payments.get(payment_id)
        if found is None:
            return _json(404, {"type": "PAYMENT_NOT_FOUND", "message": "없음"})
        return _json(200, copy.deepcopy(found))

    def _confirm(self, payment_id: str, request: Request) -> FakeReply:
        self.calls.append(("confirm", payment_id))
        found = self.payments.get(payment_id)
        if found is None:
            return _json(404, {"type": "PAYMENT_NOT_FOUND", "message": "없음"})
        if not json.loads(request.body).get("paymentToken"):
            return _json(400, {"type": "INVALID_REQUEST", "message": "토큰 없음"})
        found["status"] = "PAID"
        return self._reply("confirm", _json(200, {"payment": {"status": "PAID"}}))

    def _cancel(self, payment_id: str, request: Request) -> FakeReply:
        self.calls.append(("cancel", payment_id))
        found = self.payments.get(payment_id)
        if found is None:
            return _json(404, {"type": "PAYMENT_NOT_FOUND", "message": "없음"})
        sent = json.loads(request.body)
        amount_info = found["amount"]
        assert isinstance(amount_info, dict)
        left = int(amount_info["total"]) - int(amount_info["cancelled"])
        if found["status"] == "CANCELLED":
            return _json(409, {"type": "PAYMENT_ALREADY_CANCELLED", "message": "이미 취소"})
        if found["status"] not in ("PAID", "PARTIAL_CANCELLED"):
            return _json(409, {"type": "PAYMENT_NOT_PAID", "message": "결제 전"})
        if sent["amount"] > left or sent.get("currentCancellableAmount", left) != left:
            return _json(
                409, {"type": "CANCEL_AMOUNT_EXCEEDS_CANCELLABLE_AMOUNT", "message": "초과"}
            )
        cancels = found.setdefault("cancels", [])
        assert isinstance(cancels, list)
        cancel = {
            "status": "SUCCEEDED",
            "id": f"cancel-{len(cancels) + 1:04d}",
            "totalAmount": sent["amount"],
            "reason": sent["reason"],
            "cancelledAt": WHEN,
        }
        cancels.append(cancel)
        amount_info["cancelled"] = int(amount_info["cancelled"]) + sent["amount"]
        found["status"] = "CANCELLED" if left == sent["amount"] else "PARTIAL_CANCELLED"
        return self._reply("cancel", _json(200, {"cancellation": cancel}))
