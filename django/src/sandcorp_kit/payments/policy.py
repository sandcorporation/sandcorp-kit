"""환불 정책 확장 지점 — `request_refund` 가 새 환불을 예약하기 전에 앱·모듈이 거절할 수 있다.

정책은 `@refund_policy("<이름>")` 으로 등록하고(앱 적재 때), `(payment, amount) -> None` 이다.
거절은 예외를 던져서 한다(`RefundNotAllowed`·`Conflict`·`Rejected` …). 정책은 **검사만** 한다 —
부르는 쪽(`request_refund`)이 결제 행을 `FOR UPDATE` 로 잠근 같은 트랜잭션 안에서 부르므로,
던진 예외는 예약 행·PG 호출 없이 통째로 롤백된다. 같은 멱등 키의 재요청에는 부르지 않는다.
이 모듈은 어떤 주문 종류도 모른다 — 주문 쪽 모듈(예: 커머스)이 자기 `order_ref` 만 골라 본다.
"""

from __future__ import annotations

from collections.abc import Callable

from sandcorp_kit.core.ext.registry import Registry
from sandcorp_kit.payments.models import Payment

Policy = Callable[[Payment, int], None]

POLICIES: Registry[str, Policy] = Registry("payments.refund_policy")


def refund_policy(name: str) -> Callable[[Policy], Policy]:
    def register(fn: Policy) -> Policy:
        POLICIES.register(name, fn)
        return fn

    return register


def check_refund(payment: Payment, amount: int) -> None:
    """등록 순서대로 모든 정책을 지난다 — 하나라도 던지면 거기서 멈춘다."""
    for policy in POLICIES.all().values():
        policy(payment, amount)
