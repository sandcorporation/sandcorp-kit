"""데모 문서 — 수강료 견적서와 월 정산서 PDF(spec/modules/documents.md 「데모」).

데이터는 **서버가 원본에서 만든다** — 클라이언트는 어떤 예약·정산 기간인지만 말하고 금액·줄은 보내지
않는다(`documents.issue` 가 있어도 임의 금액의 문서를 만들 수 없다).

1. 견적서 `quote` — 예약의 수업·수강료. 멱등 키 `quote:<예약 id>`(예약마다 한 장).
2. 정산서 `settlement` — **마감한** 정산 기간의 줄. 멱등 키 `settlement:<기간 id>`.
   마감 전 기간은 거절한다(숫자가 아직 바뀔 수 있다).
3. 수강 계약서 `contract` — 예약의 수업·수강료. 멱등 키 `contract:<예약 id>`. 발행 뒤 수강생의
   연락처(이메일이 있으면 이메일, 없으면 전화)로 서명을 요청한다. 서명을 마친 계약서는 다시
   요청하지 않는다.
"""

from __future__ import annotations

from booking.models import READ_BOOKING, Booking
from booking.payments import booking_ref
from sandcorp_kit.core.errors import Conflict, NotFound
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.core.scoped import get_scoped
from sandcorp_kit.documents import service, signing
from sandcorp_kit.documents.models import Document, SignRequest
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


CLAUSES = (
    "수강료는 계약 후 7일 안에 낸다.",
    "수업 시작 전 환불은 전액 돌려준다.",
    "수업 시작 뒤 환불은 남은 회차에 비례해 돌려준다.",
)


def request_contract(principal: Principal, booking_id: int) -> tuple[Document, SignRequest]:
    """수강 계약서를 발행하고(예약마다 한 장) 수강생에게 서명을 요청한다.

    이미 서명을 마친 계약서는 `Conflict`. 서명 전이면 되풀이할 때마다 새 링크로 다시 요청하고
    앞 요청은 무효가 된다. 서명 요청 권한(`documents.sign`)은 `request_signature` 가 확인한다.
    """
    require(principal, READ_BOOKING)
    require(principal, signing.SCOPE_SIGN)  # 발행만 되고 요청이 거절되는 반쪽 상태를 막는다
    try:
        booking = get_scoped(Booking, booking_id)
    except Booking.DoesNotExist as error:
        raise NotFound("예약이 없다") from error
    student = booking.student
    contact = student.email or student.phone
    if not contact:
        raise Conflict("수강생 연락처가 없다")
    data = {
        "title": "수강 계약서",
        "customer": student.name,
        "issuer": ISSUER,
        "amount": booking.course.fee,
        "clauses": [f"{booking.course.name} 수강 계약.", *CLAUSES],
    }
    doc = service.issue(
        principal, "contract", data, key=f"contract:{booking.pk}", ref=booking_ref(booking.pk)
    )
    if doc.status == Document.Status.SIGNED:
        raise Conflict("이미 서명한 계약서다")
    req = signing.request_signature(
        principal, doc.pk, signer_name=student.name, signer_contact=contact
    )
    return doc, req
