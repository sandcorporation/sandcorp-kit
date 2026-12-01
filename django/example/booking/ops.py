"""예약의 운영 설정(spec/modules/core.md 「운영 설정」) — 재배포 없이 바꾸는 업무 정책값."""

from sandcorp_kit.core.ops import Int, ops_setting

CANCEL_HOURS = ops_setting(
    "booking.cancel_deadline_hours",
    Int(0, 168),
    default=24,
    scope="tenant",
    label="예약 취소 마감(시간 전)",
)
