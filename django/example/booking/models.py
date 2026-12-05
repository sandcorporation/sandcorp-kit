"""데모 업무 모델 — 학생·수업·예약. 모두 테넌트(학원)로 갈린다."""

from typing import ClassVar

from django.db import models

from sandcorp_kit.core.clock import now
from sandcorp_kit.core.encfields import BlindIndexField, EncryptedField
from sandcorp_kit.core.fields import FieldRule, FieldRules
from sandcorp_kit.core.models import Membership, TenantScoped
from sandcorp_kit.storage.fields import KitFileField

# 학생 연락처를 읽는 스코프(spec/modules/core.md 「필드 공개」의 예).
READ_CONTACT = "student.read_contact"
# 예약 스코프(spec/modules/perm.md 「데모」). 역할 선언은 config/settings.py.
READ_BOOKING = "booking.read"
UPDATE_BOOKING = "booking.update"
# 담당이 아닌 수업의 예약도 고치는 스코프(원장). 없으면 객체 규칙 `OwnCourseOnly` 가 막는다.
UPDATE_ANY_BOOKING = "booking.update_any"
# 수강생 목록·상세를 읽는 스코프(원장·관리자의 `student.*` 가 덮는다).
READ_STUDENT = "student.read"
# 수강생을 등록·고치는 스코프(엑셀 일괄 등록의 줄 권한).
UPDATE_STUDENT = "student.update"
# 문의를 읽고 답장하는 스코프(답장은 사람 승인 뒤 메일 — spec/modules/ai.md 「데모」).
READ_INQUIRY = "inquiry.read"
REPLY_INQUIRY = "inquiry.reply"
# 예약을 확정하는 스코프. 없으면 거부가 보안 기록에 남는다(spec/modules/audit.md).
CONFIRM_BOOKING = "booking.confirm"
# 자동화 규칙 동작의 스코프(spec/modules/ai.md 「데모」) — 원장 `booking.*` 가 덮는다.
CLASSIFY_BOOKING = "booking.classify"
REMIND_BOOKING = "booking.remind"
SUMMARIZE_BOOKING = "booking.summarize"


class Student(TenantScoped):
    name = models.CharField(max_length=100)
    phone = models.CharField(max_length=20)
    email = models.EmailField(blank=True, default="")
    # 출석 체크 코드의 해시. 어떤 출력에도 나가지 않는다.
    access_code_hash = models.CharField(max_length=128, default="")
    # 수강 종료일 — 보관 정책(`booking.student_ended`)의 기준.
    ended_on = models.DateField(null=True, blank=True)
    # 보호자 연락처 — 봉인해 저장하고, 정확히 일치 검색은 블라인드 인덱스로.
    guardian_phone = EncryptedField(blank=True, default="", db_default="")
    guardian_phone_idx = BlindIndexField("guardian_phone", normalizer="digits")
    # 등록 수업(엑셀 일괄 등록의 참조 열).
    course = models.ForeignKey(
        "Course", on_delete=models.SET_NULL, null=True, blank=True, related_name="students"
    )

    kit_fields: ClassVar[FieldRules] = {
        "name": FieldRule(pii="name"),
        "phone": FieldRule(read_scope=READ_CONTACT, pii="phone"),
        "guardian_phone": FieldRule(read_scope=READ_CONTACT, pii="phone"),
        "email": FieldRule(read_scope=READ_CONTACT, pii="email"),
        "access_code_hash": FieldRule(secret=True),
    }
    # 이력의 FK 표시값(spec/modules/audit.md 「FK 표시값」).
    kit_display: ClassVar[str] = "name"

    class Meta:
        # 엑셀 일괄 등록(upsert)의 key — 학원 안에서 연락처가 겹치지 않는다.
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(fields=["tenant", "phone"], name="booking_student_phone")
        ]

    def __str__(self) -> str:
        return self.name


class StudentAttachment(TenantScoped):
    """수강생 첨부 파일(동의서·안내문 PDF·사진) — 바이트는 저장소 모듈, 이 행은 연결만."""

    student = models.ForeignKey(Student, on_delete=models.CASCADE, related_name="attachments")
    # 같은 파일은 한 번만 붙는다(유일 제약) — purpose 가 같고 ready 인 파일만(`KitFileField`).
    file = KitFileField("student_attachment")
    created_at = models.DateTimeField()

    class Meta:
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(fields=["file"], name="booking_attachment_file")
        ]


class Course(TenantScoped):
    name = models.CharField(max_length=200)
    # 담당 강사(멤버십). 비어 있으면 원장만 이 수업의 예약을 고친다.
    instructor = models.ForeignKey(
        Membership, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    # 수강료(원). 0 이면 무료 — 결제 주문이 되지 않는다(`booking.payments`).
    fee = models.PositiveIntegerField("수강료", default=0, db_default=0)
    kit_display: ClassVar[str] = "name"

    def __str__(self) -> str:
        return self.name


class Booking(TenantScoped):
    class Status(models.TextChoices):
        REQUESTED = "requested", "신청"
        CONFIRMED = "confirmed", "확정"
        CANCELLED = "cancelled", "취소"
        # 결제(확정) 없이 오래 둔 신청 — 매일 02:00 작업 `booking.expire_unpaid` 가 바꾼다.
        EXPIRED = "expired", "만료"

    course = models.ForeignKey(
        Course, on_delete=models.PROTECT, related_name="bookings", verbose_name="수업"
    )
    student = models.ForeignKey(
        Student, on_delete=models.PROTECT, related_name="bookings", verbose_name="학생"
    )
    status = models.CharField(
        "상태", max_length=16, choices=Status.choices, default=Status.REQUESTED
    )
    memo = models.CharField("메모", max_length=200, blank=True, default="")
    starts_at = models.DateTimeField("시작", null=True, blank=True)
    created_at = models.DateTimeField("등록 시각", default=now)

    # AI 분류(규칙 「신규 예약 분류」, `AiAuthored` 배지). 값은 `automation.LABELS`.
    class Tag(models.TextChoices):
        TRIAL = "trial", "체험"
        REGULAR = "regular", "정규"
        MAKEUP = "makeup", "보강"
        OTHER = "other", "기타"

    tag = models.CharField("분류", max_length=20, blank=True, default="", choices=Tag.choices)
    # 결석 표시 시각(`automation.mark_absent`) — 규칙 「결석 연락 초안」이 걸린다.
    absent_at = models.DateTimeField("결석 표시", null=True, blank=True)

    class Meta:
        verbose_name = "예약"

    def __str__(self) -> str:
        return f"{self.student_id} — {self.course_id}"


class Inquiry(TenantScoped):
    """수강생 문의. 답장은 AI 초안 → 다른 직원 승인 → 메일(`inquiry.reply` 동작)."""

    class Status(models.TextChoices):
        OPEN = "open"
        ANSWERED = "answered"

    student = models.ForeignKey(Student, on_delete=models.PROTECT, related_name="inquiries")
    subject = models.CharField(max_length=200)
    body = models.TextField()
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.OPEN)
    reply = models.TextField(blank=True, default="")
    answered_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(default=now)

    def __str__(self) -> str:
        return self.subject


class LegacyInquiry(models.Model):
    """옛 앱의 문의 표(평문) — 이전 길 견본(`import_legacy_inquiries`)의 원본. 이전을 끝내고 한 배포
    뒤에 이 표를 지운다. 테넌트 열이 없다(옛 앱은 한 사이트였다)."""

    name = models.CharField(max_length=100)
    email = models.CharField(max_length=254, blank=True, default="")
    phone = models.CharField(max_length=30, blank=True, default="")
    contact = models.CharField(max_length=200, blank=True, default="")  # 자유 글 연락처
    category = models.CharField(max_length=30)
    message = models.TextField()
    created_at = models.DateTimeField()
    handled_at = models.DateTimeField(null=True, blank=True)

    def __str__(self) -> str:
        return f"legacy#{self.pk}"


class DailySummary(TenantScoped):
    """일일 요약(규칙 「일일 요약」, auto). 날짜마다 한 줄, 글은 AI 가 쓴다(`AiAuthored`)."""

    date = models.DateField()
    text = models.TextField()
    created_at = models.DateTimeField(default=now)

    class Meta:
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(fields=["tenant", "date"], name="booking_daily_summary_date")
        ]

    def __str__(self) -> str:
        return f"{self.date}"
