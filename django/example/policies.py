"""데모 학원 정책 — 키트가 기본값을 두지 않는 업종 값(spec/modules/payments.md).

- 중도 환불: 수강 기간을 날 수로 나눠 **쓴 금액을 10원 단위로 올린다**(= 돌려줄 금액은 10원 아래를
  버린다). 위약금·학원법 환불 기준은 학원마다 달라 여기서 정한다 — 키트는 계산만 한다.
- 정산 수수료: 월 매출(환불 뺀 금액)의 3% 를 원 단위로 버린다.
"""

from __future__ import annotations

from datetime import date

from sandcorp_kit.payments.prorate import Prorated, Rounding, prorate
from sandcorp_kit.payments.settlement import LineDraft, fee_rule

REFUND_ROUNDING = Rounding(unit=10, mode="ceil")
FEE_PERCENT = 3


def mid_term_refund(fee: int, term_start: date, term_end: date, leaves_on: date) -> Prorated:
    """수강료 `fee` 의 중도 환불 — `leaves_on` 은 마지막 수강 다음 날(서비스가 끝나는 날)."""
    return prorate(fee, term_start, term_end, leaves_on, rounding=REFUND_ROUNDING)


@fee_rule
def academy_fee(draft: LineDraft) -> int:
    """월 정산 수수료 — (매출 − 환불)의 3%, 원 단위 내림. 환불이 더 크면 0."""
    return max(draft.gross - draft.refunded, 0) * FEE_PERCENT // 100
