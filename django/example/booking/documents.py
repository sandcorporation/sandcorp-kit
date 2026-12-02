"""데모 문서 — 수강료 견적서와 월 정산서 PDF(spec/modules/documents.md 「데모」).

데이터는 **서버가 원본에서 만든다** — 클라이언트는 어떤 예약·정산 기간인지만 말하고 금액·줄은 보내지
않는다(`documents.issue` 가 있어도 임의 금액의 문서를 만들 수 없다).

1. 견적서 `quote` — 예약의 수업·수강료. 멱등 키 `quote:<예약 id>`(예약마다 한 장).
2. 정산서 `settlement` — **마감한** 정산 기간의 줄. 멱등 키 `settlement:<기간 id>`.
   마감 전 기간은 거절한다(숫자가 아직 바뀔 수 있다).
"""

from __future__ import annotations

from booking.models import READ_BOOKING, Booking
from booking.payments import booking_ref
from sandcorp_kit.core.errors import Conflict, NotFound
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.core.scoped import get_scoped
from sandcorp_kit.documents import service
from sandcorp_kit.documents.models import Document
from sandcorp_kit.payments.models import SettlementPeriod
from sandcorp_kit.payments.settlement import lines_of
from sandcorp_kit.perm.check import require

ISSUER = "한빛 학원 운영팀"


def issue_quote(principal: Principal, booking_id: int) -> Document:
    require(principal, READ_BOOKING)
    try:
        booking = get_scoped(Booking, booking_id)
    except Booking.DoesNotExist as error:
        raise NotFound("예약이 없다") from error
    if booking.course.fee <= 0:
        raise Conflict("수강료가 없는 수업이다")
    data = {
        "customer": booking.student.name,
        "issuer": ISSUER,
        "lines": [
            {"name": f"{booking.course.name} 수강료", "qty": 1, "unit_price": booking.course.fee}
        ],
    }
    return service.issue(
        principal, "quote", data, key=f"quote:{booking.pk}", ref=booking_ref(booking.pk)
    )


def issue_settlement(principal: Principal, period_id: str) -> Document:
    """마감한 기간의 정산서. 줄을 읽는 권한(`payments.settle_read`)은 `lines_of` 가 확인한다."""
    period, lines = lines_of(principal, period_id)
    if period.status != SettlementPeriod.Status.CLOSED:
        raise Conflict("마감하지 않은 정산 기간이다", extra={"status": period.status})
    if not lines:
        raise Conflict("정산 줄이 없는 기간이다")
    data = {
        "period": period.key,
        "issuer": ISSUER,
        "lines": [
            {
                "target": line.target,
                "payment_count": line.payment_count,
                "gross": line.gross,
                "refunded": line.refunded,
                "fee": line.fee,
                "payout": line.payout,
            }
            for line in lines
        ],
    }
    return service.issue(
        principal, "settlement", data, key=f"settlement:{period.pk}", ref=f"period:{period.pk}"
    )
