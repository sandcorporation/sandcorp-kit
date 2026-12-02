"""데모 보관 정책 — 수강 종료 3년이 지난 수강생을 익명화한다(spec/modules/privacy.md 「보관 정책」).

수강생 행은 예약(PROTECT)이 매달려 있어 지우지 않고 식별 열을 묘비로 바꾼다. 딸린 것: 첨부(행·파일),
예약 메모. 결제 기록(`booking:<예약 id>` 주문)은 전자상거래법상 5년 보관이라
`legal_hold` 로 따로 둔다.
"""

from collections.abc import Iterable

from django.db import models

from booking.models import Booking, Student, StudentAttachment
from sandcorp_kit.payments.models import Payment
from sandcorp_kit.privacy.retention import (
    DeleteFiles,
    DeleteRows,
    LegalHold,
    Linked,
    RetentionPolicy,
    ScrubRows,
    register,
)
from sandcorp_kit.storage.models import StoredFile

NAME = "booking.student_ended"


def _payments(student: models.Model) -> models.QuerySet[Payment]:
    ids = Booking.objects.filter(student_id=student.pk).values_list("pk", flat=True)
    return Payment.objects.filter(order_ref__in=[f"booking:{pk}" for pk in ids])


def _links(student: models.Model) -> Iterable[Linked]:
    attachments = StudentAttachment.objects.filter(student_id=student.pk)
    yield DeleteFiles(StoredFile.objects.filter(pk__in=attachments.values("file_id")))
    yield DeleteRows(attachments)
    yield ScrubRows(Booking.objects.filter(student_id=student.pk), {"memo": ""})


POLICY = RetentionPolicy(
    NAME,
    Student,
    basis_field="ended_on",
    period="3y",
    action="anonymize",
    anonymize={
        "name": "탈퇴 회원",
        "phone": lambda student: f"purged-{student.pk}",
        "email": "",
        "guardian_phone": "",
        "access_code_hash": "",
    },
    subject_links=_links,
    legal_hold=(
        LegalHold(
            Payment,
            select=_payments,
            basis="전자상거래법 제6조 — 계약·결제 기록 5년",
            period="5y",
            since_field="created_at",
        ),
    ),
)


def register_policy() -> None:
    register(POLICY)
