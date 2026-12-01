"""데모 서비스 함수. 첫 인자는 `Principal`, 테넌트 행은 `get_scoped` 로만 찾는다."""

from collections.abc import Mapping
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from django.db import models, transaction

from booking.models import (
    CONFIRM_BOOKING,
    READ_BOOKING,
    UPDATE_BOOKING,
    UPDATE_STUDENT,
    Booking,
    Course,
    Student,
)
from booking.notify import BOOKING_CONFIRMED, CLASS_REMINDER
from sandcorp_kit.core.context import current_tenant
from sandcorp_kit.core.errors import InvalidArgs
from sandcorp_kit.core.ids import new_ulid
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.core.scoped import get_scoped
from sandcorp_kit.jobs import calls as jobs
from sandcorp_kit.notify import service as notify
from sandcorp_kit.perm.check import require
from sandcorp_kit.sheets.spec import CellError


def get_booking(principal: Principal, booking_id: int) -> Booking:
    require(principal, READ_BOOKING)
    return get_scoped(Booking, booking_id)


def change_course(principal: Principal, booking_id: int, course_id: int) -> Booking:
    """예약을 다른 수업으로 옮긴다. 다른 학원의 수업이면 `Course.DoesNotExist`.

    객체 규칙은 옮기기 전과 뒤 둘 다 — 담당 강사는 자기 수업 사이에서만 옮긴다.
    """
    require(principal, UPDATE_BOOKING)
    booking = get_scoped(Booking, booking_id)
    require(principal, UPDATE_BOOKING, booking)
    booking.course = get_scoped(Course, course_id)
    require(principal, UPDATE_BOOKING, booking)
    booking.save(update_fields=["course"])
    return booking


def update_booking(
    principal: Principal, booking_id: int, *, memo: str | None, status: str | None
) -> Booking:
    """메모를 고치고 상태를 바꾼다. 한 트랜잭션 — 상태 바꾸기가 거부되면 메모도 그대로다.

    `booking.update` 와 객체 규칙(담당 강사, 원장은 `booking.update_any`)이 필요하고,
    `confirmed` 로 바꾸려면 `booking.confirm` 도 필요하고, 확정 메일이 같은 트랜잭션에 쌓인다.
    거부는 롤백 뒤에도 보안 기록에 남는다(`require`).
    """
    require(principal, UPDATE_BOOKING)
    # 객체 규칙(담당 강사만)은 트랜잭션 밖에서 — 거부 기록이 어느 DB 에서나 남는다.
    require(principal, UPDATE_BOOKING, get_scoped(Booking, booking_id))
    with transaction.atomic():
        booking = get_scoped(Booking, booking_id)
        if memo is not None:
            booking.memo = memo
            booking.save(update_fields=["memo"])
        if status is not None and status != booking.status:
            if status == Booking.Status.CONFIRMED:
                require(principal, CONFIRM_BOOKING, booking)
            booking.status = status
            booking.save(update_fields=["status"])
            if status == Booking.Status.CONFIRMED:
                notify_confirmed(booking)
            sync_reminder(booking)
        return booking


def notify_confirmed(booking: Booking) -> None:
    """예약 확정 메일. 같은 트랜잭션에 쌓고 커밋 뒤 워커가 보낸다(메일 없는 학생은 건너뜀)."""
    student = booking.student
    if not student.email:
        return
    notify.send(
        BOOKING_CONFIRMED,
        to=student.email,
        vars={
            "academy": current_tenant().name,
            "student": student.name,
            "course": booking.course.name,
        },
        related=booking,
    )


SEOUL = ZoneInfo("Asia/Seoul")


def sync_reminder(booking: Booking) -> None:
    """수업 전날 알림톡 예약을 예약 상태·시간에 맞춘다(호출한 쪽 트랜잭션 안에서).

    확정 + 시간 있음 → 시작 24시간 전에 `send_class_reminder` 1회를 `schedule_at` 으로 쌓는다.
    시간이 바뀌면 쌓인 호출을 취소하고 새로 쌓고, 취소·만료·시간 지우기면 취소한다. 이미 부른
    호출은 건드리지 않는다(부를 때 상태·시간을 다시 본다).
    """
    prefix = f"{CLASS_REMINDER}|{booking.pk}|"
    wanted = booking.status == Booking.Status.CONFIRMED and booking.starts_at is not None
    stamp = booking.starts_at.isoformat() if booking.starts_at is not None else ""
    keep = False
    for row in jobs.pending(prefix):
        if wanted and not keep and row.payload.get("args", {}).get("starts_at") == stamp:
            keep = True
            continue
        jobs.cancel(row)
    if not wanted or keep:
        return
    assert booking.starts_at is not None
    jobs.schedule_at(
        send_class_reminder,
        booking.starts_at - timedelta(days=1),
        {"booking_id": booking.pk, "starts_at": stamp},
        key=f"{prefix}{new_ulid()}",
    )


@jobs.task
def send_class_reminder(booking_id: int, starts_at: str) -> None:
    """예약된 시각에 워커가 부른다(학원 문맥). 그새 확정이 풀렸거나 시간이 바뀌었으면 보내지 않는다.

    다시 불려도 1통 — 알림 멱등 키가 예약·시간으로 정해진다.
    """
    booking = Booking.objects.select_related("student", "course").filter(pk=booking_id).first()
    if booking is None or booking.status != Booking.Status.CONFIRMED:
        return
    if booking.starts_at is None or booking.starts_at.isoformat() != starts_at:
        return
    notify.send(
        CLASS_REMINDER,
        to=booking.student.phone,
        vars={
            "student": booking.student.name,
            "course": booking.course.name,
            "time": booking.starts_at.astimezone(SEOUL).strftime("%H:%M"),
        },
        related=booking,
        idempotency_key=f"{CLASS_REMINDER}|{booking.pk}|{starts_at}",
    )


# 신청(`requested`)을 결제(확정) 없이 이만큼 두면 만료한다.
EXPIRE_AFTER = timedelta(days=2)


def expire_unpaid(cutoff: datetime) -> int:
    """지금 학원의 `created_at <= cutoff` 인 신청을 만료한다. 만료한 수(다시 돌면 0).

    행마다 잠그고 다시 확인한다 — 그새 확정된 예약은 건드리지 않는다. 감사 기록이 남는다.
    """
    expired = 0
    candidates = Booking.objects.filter(status=Booking.Status.REQUESTED, created_at__lte=cutoff)
    for pk in list(candidates.values_list("pk", flat=True)):
        with transaction.atomic():
            booking = (
                Booking.objects.select_for_update()
                .filter(pk=pk, status=Booking.Status.REQUESTED)
                .first()
            )
            if booking is None:
                continue
            booking.status = Booking.Status.EXPIRED
            booking.save(update_fields=["status"])
            sync_reminder(booking)
            expired += 1
    return expired


UPDATABLE = frozenset({"memo", "starts_at"})


def update(principal: Principal, booking_id: int, changes: Mapping[str, object]) -> Booking:
    """메모·시간만 고친다(MCP `update_booking`). 상태는 `update_booking`·전용 동작으로만.

    `changes` 의 키만 바꾼다(`starts_at=None` 은 시간 지우기). 권한은 `update_booking` 과 같다.
    """
    if not changes or not changes.keys() <= UPDATABLE:
        raise InvalidArgs("고칠 수 없는 값이다", fields={k: ["not_allowed"] for k in changes})
    require(principal, UPDATE_BOOKING)
    require(principal, UPDATE_BOOKING, get_scoped(Booking, booking_id))
    with transaction.atomic():
        booking = get_scoped(Booking, booking_id)
        for name, value in changes.items():
            setattr(booking, name, value)
        booking.save(update_fields=list(changes))
        if "starts_at" in changes:
            sync_reminder(booking)
        return booking


def course_by_name(name: object) -> Course:
    """엑셀 「수업」 칸 → 지금 학원의 수업. 없으면(다른 학원 수업 포함) `not_found`."""
    course = Course.objects.filter(name=str(name)).order_by("pk").first()
    if course is None:
        raise CellError("not_found", "그런 수업이 없다")
    return course


STUDENT_FIELDS = {"name": "name", "phone": "phone", "email": "email", "course__name": "course"}


def import_student(
    principal: Principal, values: Mapping[str, object], existing: models.Model | None
) -> Student:
    """엑셀 일괄 등록의 줄 저장(upsert, key 연락처). 파일에 있는 열만, 바뀐 필드만 저장한다."""
    require(principal, UPDATE_STUDENT)
    student = existing if isinstance(existing, Student) else Student()
    changed = []
    for column, name in STUDENT_FIELDS.items():
        if column not in values:
            continue
        value = values[column]
        if name == "email" and value is None:
            value = ""
        if getattr(student, name) != value:
            setattr(student, name, value)
            changed.append(name)
    if student.pk is None:
        student.save()
    elif changed:
        student.save(update_fields=changed)
    return student
