"""데모 시트 — 예약 목록 내보내기. 목록 정의(`booking.lists.BOOKINGS`)를 그대로 쓴다."""

from booking.lists import BOOKINGS
from booking.models import Booking
from sandcorp_kit.sheets.spec import Column, SheetSpec

STATUS_LABELS: dict[str, str] = {
    Booking.Status.REQUESTED: "신청",
    Booking.Status.CONFIRMED: "확정",
    Booking.Status.CANCELLED: "취소",
    Booking.Status.EXPIRED: "만료",
}

BOOKING_SHEET = SheetSpec(
    "bookings",
    BOOKINGS,
    title="예약",
    columns=[
        Column("번호", "id", "int"),
        Column("상태", "status", "choice", choices=STATUS_LABELS, example="신청"),
        Column("수업 시작", "starts_at", "datetime", example="2026-03-05 18:00"),
        Column("수업", "course__name", required=True, example="수학 1반"),
        Column("학생", "student__name", required=True, example="가상 학생 1"),
        Column("연락처", "student__phone", "phone", example="010-0000-0001"),
        Column("메모", "memo"),
    ],
)
