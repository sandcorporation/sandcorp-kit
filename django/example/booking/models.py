"""데모 업무 모델 — 학생·수업·예약. 모두 테넌트(학원)로 갈린다."""

from typing import ClassVar

from django.db import models

from sandcorp_kit.core.fields import FieldRule, FieldRules
from sandcorp_kit.core.models import TenantScoped

# 학생 연락처를 읽는 스코프(spec/modules/core.md 「필드 공개」의 예).
READ_CONTACT = "student.read_contact"
# 예약을 확정하는 스코프. 없으면 거부가 보안 기록에 남는다(spec/modules/audit.md).
CONFIRM_BOOKING = "booking.confirm"


class Student(TenantScoped):
    name = models.CharField(max_length=100)
    phone = models.CharField(max_length=20)
    # 출석 체크 코드의 해시. 어떤 출력에도 나가지 않는다.
    access_code_hash = models.CharField(max_length=128, default="")

    kit_fields: ClassVar[FieldRules] = {
        "phone": FieldRule(read_scope=READ_CONTACT),
        "access_code_hash": FieldRule(secret=True),
    }

    class Meta:
        # 데모가 이 Django 권한을 `student.read_contact` 스코프로 바꾼다(역할은 K05).
        permissions = [("read_contact", "학생 연락처 읽기")]  # noqa: RUF012 — Django Meta

    def __str__(self) -> str:
        return self.name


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
    student = models.ForeignKey(Student, on_delete=models.PROTECT, related_name="bookings")
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.REQUESTED)
    memo = models.CharField(max_length=200, blank=True, default="")

    class Meta:
        # 데모가 이 Django 권한을 `booking.confirm` 스코프로 바꾼다(역할은 K05).
        permissions = [("confirm_booking", "예약 확정")]  # noqa: RUF012 — Django Meta

    def __str__(self) -> str:
        return f"{self.student_id} — {self.course_id}"
