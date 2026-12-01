"""데모 시트 — 예약 목록 내보내기, 수강생 내보내기·일괄 등록. 목록 정의를 그대로 쓴다."""

from booking import services
from booking.lists import BOOKINGS, STUDENTS
from booking.models import UPDATE_STUDENT, Booking
from sandcorp_kit.sheets.spec import Column, SheetSpec, register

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

# 수강생 일괄 등록 — 연락처가 key(upsert). 「수업」은 지금 학원의 수업 이름(참조).
STUDENT_SHEET = register(
    SheetSpec(
        "students",
        STUDENTS,
        title="수강생",
        columns=[
            Column("이름", "name", required=True, example="가상 학생 1"),
            Column("연락처", "phone", "phone", required=True, example="010-0000-0001"),
            Column("이메일", "email", "email", example="student1@example.com"),
            Column("수업", "course__name", parse=services.course_by_name, example="수학 1반"),
        ],
        key_fields=("phone",),
        mode="upsert",
        save_row=services.import_student,
        write_scope=UPDATE_STUDENT,
    )
)
