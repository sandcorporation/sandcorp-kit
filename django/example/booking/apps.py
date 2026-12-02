from django.apps import AppConfig


class BookingConfig(AppConfig):
    name = "booking"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self) -> None:
        import policies  # noqa: F401 — 정산 수수료 규칙 등록

        from booking import (  # noqa: F401 — 객체 규칙·예약 이벤트·후속 처리기·주문 해석기 등록
            attachments,
            automation,
            followups,
            payments,
            retention,
            rules,
        )
        from booking.models import Booking, Inquiry, Student
        from sandcorp_kit.audit.tracking import track

        track(
            Booking, fields=["course", "student", "status", "memo", "starts_at", "tag", "absent_at"]
        )
        attachments.register_purpose()
        retention.register_policy()
        track(Inquiry, fields=["status", "reply", "answered_at"])
        track(Student, fields=["name", "phone", "email", "course", "access_code_hash"])
