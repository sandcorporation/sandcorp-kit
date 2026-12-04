"""결제·환불 전이표 — 표 모양은 벡터(`spec/vectors/payments/transitions-*.json`)와 같고, 표 밖의
이동은 거부한다(규약: spec/modules/payments.md 「전이표」)."""

from __future__ import annotations

import pytest

from sandcorp_kit.core.transitions import IllegalTransition
from sandcorp_kit.payments.service import PAYMENTS, REFUNDS
from tests.vectors import load


def test_tables_match_vectors() -> None:
    assert PAYMENTS.as_table() == load("payments/transitions-payment.json")
    assert REFUNDS.as_table() == load("payments/transitions-refund.json")


@pytest.mark.parametrize(
    ("source", "edge"),
    [
        ("cancelled", "to_paid"),  # 끝난 결제는 되살리지 않는다
        ("failed", "to_paid"),
        ("expired", "to_paid"),
        ("paid", "to_pending"),  # 낡은 조회가 paid 를 pending 으로 되돌리지 못한다
        ("paid", "to_ready"),
        ("partial_cancelled", "to_paid"),
    ],
)
def test_payment_rejects_moves_outside_the_table(source: str, edge: str) -> None:
    with pytest.raises(IllegalTransition):
        PAYMENTS.check(source, edge)


@pytest.mark.parametrize(
    ("source", "edge"),
    [
        ("completed", "fail"),  # 완료된 환불은 실패로 바뀌지 않는다
        ("failed", "complete"),
        ("reserved", "fail"),  # 요청 전에는 실패도 없다(예약 해제는 unsent 가 아니라 삭제 규칙)
        ("unknown", "request"),
    ],
)
def test_refund_rejects_moves_outside_the_table(source: str, edge: str) -> None:
    with pytest.raises(IllegalTransition):
        REFUNDS.check(source, edge)
