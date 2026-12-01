from django.apps import AppConfig


class BookingConfig(AppConfig):
    name = "booking"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self) -> None:
        from booking import rules  # noqa: F401 — 객체 규칙 등록
        from booking.models import Booking, Inquiry, Student
        from sandcorp_kit.audit.tracking import track

        track(Booking, fields=["course", "student", "status", "memo", "starts_at"])
        track(Inquiry, fields=["status", "reply", "answered_at"])
        track(Student, fields=["name", "phone", "email", "course", "access_code_hash"])
