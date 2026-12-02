"""데모 수강생 첨부 — 저장소 모듈(M11)의 purpose·`KitFileField`·`attach` 를 쓴다.

올리기·내려받기는 `/kit/storage/` 가 한다(서명 주소). 여기는 「이 파일이 이 수강생의 첨부다」라는
연결만 만든다 — 파일은 ready·purpose `student_attachment`·지금 학원의 것이어야 한다.
"""

from datetime import timedelta

from django.db import IntegrityError, transaction

from booking.models import READ_CONTACT, UPDATE_STUDENT, Student, StudentAttachment
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.errors import Conflict
from sandcorp_kit.core.integrity import is_violation
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.core.scoped import get_scoped
from sandcorp_kit.perm.check import require
from sandcorp_kit.storage import service as storage
from sandcorp_kit.storage.fields import attach
from sandcorp_kit.storage.models import StoredFile
from sandcorp_kit.storage.policy import purpose, registered

PURPOSE = "student_attachment"
# 사진·PDF 만, 5MB 까지. 올리고 내려받는 권한은 수강생 관리·연락처 열람과 같다.
MAX_SIZE = 5 * 1024 * 1024
CONTENT_TYPES = ("application/pdf", "image/png", "image/jpeg")
RETAIN = timedelta(days=365 * 3)


def register_purpose() -> None:
    if (
        registered(PURPOSE) is not None
    ):  # 앱 적재가 시험 안에서 다시 돌아도 한 번만(봉인 뒤 중복 등록 방지)
        return
    purpose(
        PURPOSE,
        max_size=MAX_SIZE,
        content_types=CONTENT_TYPES,
        write_scope=UPDATE_STUDENT,
        read_scope=READ_CONTACT,
        retain=RETAIN,
    )


def attach_file(principal: Principal, student_id: int, file_id: str) -> StudentAttachment:
    """`file_id`(ready) 를 수강생에게 붙인다. 이미 붙은 파일이면 `Conflict`(409)."""
    require(principal, UPDATE_STUDENT)
    student = get_scoped(Student, student_id)
    stored = attach(principal, file_id, PURPOSE)
    try:
        with transaction.atomic():
            return StudentAttachment.objects.create(student=student, file=stored, created_at=now())
    except IntegrityError as error:
        if is_violation(error, StudentAttachment, "booking_attachment_file"):
            raise Conflict("이미 붙은 파일이다") from None
        raise


def list_attachments(principal: Principal, student_id: int) -> list[StudentAttachment]:
    require(principal, READ_CONTACT)
    student = get_scoped(Student, student_id)
    return list(
        StudentAttachment.objects.filter(student=student, file__status=StoredFile.Status.READY)
        .select_related("file")
        .order_by("created_at", "pk")
    )


def download_url(principal: Principal, student_id: int, attachment_id: int) -> str:
    """첨부의 서명된 GET 주소 — 저장소의 읽기 권한 규칙을 그대로 지난다."""
    stored = _attachment(principal, student_id, attachment_id, READ_CONTACT).file
    return storage.download_url(principal, stored.pk)


def remove(principal: Principal, student_id: int, attachment_id: int) -> None:
    """연결과 파일을 함께 지운다(파일은 `deleted`, 객체 삭제)."""
    attachment = _attachment(principal, student_id, attachment_id, UPDATE_STUDENT)
    file_id = attachment.file_id
    # 한 트랜잭션 — 바이트 삭제가 실패하면 연결도 되돌아가 다시 지울 수 있다(연결만 끊겨 개인정보
    # 파일이 가리키는 곳 없이 남는 일이 없다).
    with transaction.atomic():
        attachment.delete()
        storage.delete_file(principal, file_id)


def _attachment(
    principal: Principal, student_id: int, attachment_id: int, scope: str
) -> StudentAttachment:
    require(principal, scope)
    student = get_scoped(Student, student_id)
    attachment = get_scoped(StudentAttachment, attachment_id)
    if attachment.student_id != student.pk:
        raise StudentAttachment.DoesNotExist
    return attachment
