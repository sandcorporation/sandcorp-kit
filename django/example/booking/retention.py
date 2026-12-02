"""데모 보관 정책 — 수강 종료 3년이 지난 수강생을 익명화한다(spec/modules/privacy.md 「보관 정책」).

수강생 행은 예약(PROTECT)이 매달려 있어 지우지 않고 식별 열을 묘비로 바꾼다. 딸린 것: 첨부(행·파일),
예약 메모, 문의, 알림(`Message` — 학생·예약·문의에 묶인 것), 그 문의·예약의 AI 실행·제안, 견적서
(`Document`·PDF). 결제 기록(`booking:<예약 id>` 주문)은 전자상거래법상 5년 보관이라 `legal_hold` 로
따로 둔다. 서명한 계약서(`Document` contract·`SignRequest`)는 계약 기록이라
이 정책이 건드리지 않는다(만료 파기는 후속 — spec/modules/privacy.md 「남은 것」).
"""

from collections.abc import Iterable

from django.db import models
from django.db.models import Q

from booking.models import Booking, Inquiry, Student, StudentAttachment
from sandcorp_kit.ai.models import AiRun, Proposal
from sandcorp_kit.documents.models import Document
from sandcorp_kit.notify.models import Message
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


def _ids(rows: models.QuerySet[models.Model]) -> list[str]:
    return [str(pk) for pk in rows.values_list("pk", flat=True)]


def _links(student: models.Model) -> Iterable[Linked]:
    attachments = StudentAttachment.objects.filter(student_id=student.pk)
    yield DeleteFiles(StoredFile.objects.filter(pk__in=attachments.values("file_id")))
    yield DeleteRows(attachments)
    bookings = Booking.objects.filter(student_id=student.pk)
    yield ScrubRows(bookings, {"memo": ""})
    inquiries = Inquiry.objects.filter(student_id=student.pk)
    yield ScrubRows(inquiries, {"subject": "파기됨", "body": "파기됨", "reply": ""})
    booking_ids, inquiry_ids = _ids(bookings), _ids(inquiries)
    related = {
        Student._meta.label_lower: [str(student.pk)],
        Booking._meta.label_lower: booking_ids,
        Inquiry._meta.label_lower: inquiry_ids,
    }
    # 알림 본문·변수·수신자 — 학생·예약·문의에 묶인 것
    sent = Q(pk__in=[])
    for label, ids in related.items():
        sent |= Q(related_type=label, related_id__in=ids)
    yield ScrubRows(
        Message.objects.filter(sent),
        {"subject": "", "body": "파기됨", "vars": {}, "recipient": "파기됨", "error": ""},
    )
    # 제안(문의 답장 초안 등)과 AI 실행(입력·출력)
    proposed = Q(pk__in=[])
    for label, ids in related.items():
        proposed |= Q(target_type=label, target_id__in=ids)
    yield ScrubRows(
        Proposal.objects.filter(proposed),
        {"payload": {}, "draft_text": "", "reason": "", "decision_note": ""},
    )
    refs = [f"booking:{pk}" for pk in booking_ids] + [f"inquiry:{pk}" for pk in inquiry_ids]
    yield ScrubRows(
        AiRun.objects.filter(input_ref__in=refs),
        {"input_text": "", "output": None, "error": ""},
    )
    # 견적서 — 발행한 PDF(바이트)와 데이터 스냅숏. 서명한 계약서는 건드리지 않는다.
    quotes = Document.objects.filter(type="quote", ref__in=[f"booking:{pk}" for pk in booking_ids])
    yield DeleteFiles(StoredFile.objects.filter(pk__in=quotes.values("file_id")))
    yield ScrubRows(quotes, {"data": {}})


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
