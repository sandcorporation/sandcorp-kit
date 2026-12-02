"""결제 오류(spec/modules/core.md 「오류 계약표」의 payments 행)."""

from __future__ import annotations

from collections.abc import Mapping

from sandcorp_kit.core.errors import Conflict, FieldErrors, NeedsHuman, NotPermitted, Rejected


class PaymentMismatch(Conflict):
    """PG 응답·클라이언트 결과가 키트 `Payment` 와 맞지 않는다(상점·결제 id·주문·금액·통화·PG 거래).
    `extra.reasons` 는 어긋난 칸 이름(값 없음)."""

    code = "payment_mismatch"


class RefundNotAllowed(Conflict):
    """환불할 수 없다 — 결제 상태가 아니거나 환불 가능액을 넘는다. `extra.reason` ∈ state·
    exceeds·partial·idempotency."""

    code = "refund_not_allowed"


class GatewayRejected(Rejected):
    """PG 가 요청을 확정적으로 거절했다(4xx — 효과 없음). `extra.pg_code` 는 PG 오류 코드."""

    code = "payment_rejected"

    def __init__(
        self,
        pg_code: str,
        message: str = "",
        *,
        fields: FieldErrors | None = None,
        extra: Mapping[str, str] | None = None,
    ) -> None:
        super().__init__(
            message or "결제 대행사가 요청을 거절했다",
            fields=fields,
            extra={**(extra or {}), "pg_code": pg_code},
        )
        self.pg_code = pg_code


class Uncertain(NeedsHuman):
    """요청 바이트가 나간 뒤 결과를 모른다(시간 초과·5xx·응답 읽기 실패) — 재조회로 확정한다."""

    code = "payment_uncertain"


class WebhookRejected(NotPermitted):
    """웹훅 서명·형식이 틀리다(401). `reason` 은 보안 기록용 이름 — 응답 본문에는 없다."""

    code = "invalid_signature"
    status = 401

    def __init__(
        self,
        reason: str,
        message: str = "",
        *,
        fields: FieldErrors | None = None,
        extra: Mapping[str, str] | None = None,
    ) -> None:
        super().__init__(message or "웹훅 서명을 받지 않았다", fields=fields, extra=extra)
        self.reason = reason


class OrderNotPayable(Conflict):
    """이 주문은 지금 결제를 시작할 수 없다 — 이미 진행 중이거나 결제됐다. `extra.status` 는
    마지막 결제 시도의 상태."""

    code = "order_not_payable"


class SettlementConflict(Conflict):
    """정산 기간을 이 상태·값으로 다룰 수 없다. `extra.reason` ∈ overlap(다른 기간과 겹침)·
    bounds(같은 key 에 다른 기간)·state(조정은 마감한 기간에만)."""

    code = "settlement_conflict"


class PeriodClosed(Conflict):
    """마감한 정산 기간의 정규 줄·기간은 바꿀 수 없다 — 고칠 것은 조정 줄(`adjustment`)로 더한다."""

    code = "settlement_period_closed"
