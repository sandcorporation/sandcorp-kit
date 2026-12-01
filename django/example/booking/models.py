"""데모 업무 모델 — 수업과 예약. 둘 다 테넌트(학원)로 갈린다."""

from django.db import models

from sandcorp_kit.core.models import TenantScoped


class Course(TenantScoped):
    name = models.CharField(max_length=200)

    def __str__(self) -> str:
        return self.name


class Booking(TenantScoped):
    class Status(models.TextChoices):
        REQUESTED = "requested"
        CONFIRMED = "confirmed"
        CANCELLED = "cancelled"

    course = models.ForeignKey(Course, on_delete=models.PROTECT, related_name="bookings")
    student_name = models.CharField(max_length=100)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.REQUESTED)

    def __str__(self) -> str:
        return f"{self.student_name} — {self.course_id}"
