"""`track` — 저장·삭제 diff, secret 가리기, 출처(via), 같은 트랜잭션 롤백, 필드 공개, 로그 필터."""

import logging
from collections.abc import Callable, Iterator

import pytest
from booking.models import READ_CONTACT, Booking, Course, Student
from django.core.exceptions import ImproperlyConfigured
from django.db import transaction
from django.db.models.signals import post_delete, post_save, pre_save

from sandcorp_kit.audit import tracking
from sandcorp_kit.audit.context import audit_context
from sandcorp_kit.audit.history import history
from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.audit.record import record_change
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.logs import RedactSecrets
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.principal import Principal, Via
from tests.people import member

pytestmark = pytest.mark.django_db


def _principal(via: Via = "web") -> Principal:
    return Principal(iss="kit:session", sub="7", kind="user", via=via, display="teacher")


@pytest.fixture
def hanbit() -> Tenant:
    return Tenant.objects.create(slug="hanbit", name="한빛")


def _changes(action: str) -> list[dict[str, list[object]]]:
    return [e.changes for e in AuditEvent.objects.filter(action=action).order_by("at")]


def test_create_update_delete_record_only_changed_fields(hanbit: Tenant) -> None:
    with with_tenant(hanbit), audit_context(_principal()):
        math = Course.objects.create(name="수학")
        kim = Student.objects.create(name="가상 학생 김", phone="010-0000-1234")
        booking = Booking.objects.create(course=math, student=kim, memo="첫 메모")
        booking.memo = "둘째 메모"
        booking.save()
        booking.save()  # 바뀐 것 없음 → 기록 없음
        booking_id = booking.pk
        booking.delete()

    created = _changes("booking.created")
    assert created == [
        {
            "course": [None, math.pk],
            "student": [None, kim.pk],
            "status": [None, "requested"],
            "memo": [None, "첫 메모"],
            "starts_at": [None, None],
            "tag": [None, ""],
            "absent_at": [None, None],
        }
    ]
    assert _changes("booking.updated") == [{"memo": ["첫 메모", "둘째 메모"]}]
    deleted = AuditEvent.objects.get(action="booking.deleted")
    assert deleted.target_type == "booking"
    assert deleted.target_id == str(booking_id)
    assert deleted.tenant_id == hanbit.pk
    assert deleted.changes["memo"] == ["둘째 메모", None]


def test_update_fields_limits_the_diff(hanbit: Tenant) -> None:
    with with_tenant(hanbit):
        booking = Booking.objects.create(
            course=Course.objects.create(name="수학"),
            student=Student.objects.create(name="가상 학생", phone="010-0000-0001"),
        )
        booking.memo = "저장 안 됨"
        booking.status = "confirmed"
        booking.save(update_fields=["status"])
    assert _changes("booking.updated") == [{"status": ["requested", "confirmed"]}]


def test_secret_field_is_masked(hanbit: Tenant) -> None:
    with with_tenant(hanbit):
        kim = Student.objects.create(name="가상 학생", phone="010-0000-0001", access_code_hash="h1")
        kim.access_code_hash = "h2"
        kim.save()
        kim.access_code_hash = "h2"
        kim.save()  # 같은 값 → 기록 없음
    assert _changes("student.created")[0]["access_code_hash"] == ["***", "***"]
    assert _changes("student.updated") == [{"access_code_hash": ["***", "***"]}]
    stored = str(list(AuditEvent.objects.values_list("changes", "meta")))
    assert "h1" not in stored and "h2" not in stored


@pytest.mark.parametrize("via", ["mcp", "ai", "import", "job"])
def test_actor_and_source_come_from_context(hanbit: Tenant, via: Via) -> None:
    with with_tenant(hanbit), audit_context(_principal(via), request_id="req-1", ip="192.0.2.1"):
        Student.objects.create(name="가상 학생 1", phone="010-0000-0001")
    with with_tenant(hanbit):
        Student.objects.create(name="가상 학생 2", phone="010-0000-0002")
    first, second = AuditEvent.objects.filter(action="student.created").order_by("at")
    assert (first.via, first.actor_sub, first.actor_kind, first.actor_display) == (
        via,
        "7",
        "user",
        "teacher",
    )
    assert (first.request_id, first.ip) == ("req-1", "192.0.2.1")
    assert (second.actor_kind, second.via) == ("system", "job")


def test_rolled_back_change_leaves_no_audit(hanbit: Tenant) -> None:
    with with_tenant(hanbit), pytest.raises(RuntimeError), transaction.atomic():
        Student.objects.create(name="가상 학생", phone="010-0000-0001")
        assert AuditEvent.objects.count() == 1
        raise RuntimeError
    assert not AuditEvent.objects.exists()


def test_history_hides_fields_the_reader_cannot_read(hanbit: Tenant) -> None:
    with with_tenant(hanbit):
        kim = Student.objects.create(name="가상 학생", phone="010-0000-0001")
        kim.phone = "010-0000-0002"
        kim.name = "가상 학생 김"
        kim.save()
        plain = history(kim)
        reader = history(kim, scopes={READ_CONTACT})
    assert [i["action"] for i in plain] == ["student.created", "student.updated"]
    # 이름·연락처는 개인정보(M13) — 감사 행에도 마스킹한 값만 남는다.
    assert plain[1]["changes"] == {"name": ["가***생", "가*****김"]}
    assert reader[1]["changes"]["phone"] == ["010-****-0001", "010-****-0002"]
    assert plain[0]["actor"]["kind"] == "system" and plain[0]["ai_draft"] is None


def test_explicit_record_redacts_secret_meta(hanbit: Tenant) -> None:
    with with_tenant(hanbit):
        event = record_change(
            "booking.bulk_cancelled",
            target_type="booking",
            target_id="*",
            changes={"status": ("requested", "cancelled")},
            meta={"count": 3, "access_code_hash": "h", "rate": 0.5},
        )
    event.refresh_from_db()
    assert event.meta == {"count": 3, "access_code_hash": "***", "rate": "0.5"}
    assert event.tenant_id == hanbit.pk


def test_log_filter_removes_secret_values(caplog: pytest.LogCaptureFixture) -> None:
    logger = logging.getLogger("kit.test")
    logger.addFilter(RedactSecrets())
    try:
        with caplog.at_level(logging.INFO, logger="kit.test"):
            logger.info("학생 %s", {"name": "가상", "access_code_hash": "h1"})
            logger.info("로그인", extra={"password": "pw1"})
            logger.info({"token": [{"password": "pw2"}]})
    finally:
        logger.filters.clear()
    text = caplog.text + str([r.__dict__ for r in caplog.records])
    assert "h1" not in text and "pw1" not in text and "pw2" not in text
    assert "***" in caplog.records[0].getMessage()


@pytest.fixture
def track_course() -> Iterator[Callable[..., None]]:
    """시험 안에서만 `Course` 를 추적한다. 끝나면 신호·등록을 걷는다."""

    def run(*args: object, **kwargs: object) -> None:
        tracking.track(Course, *args, **kwargs)  # type: ignore[arg-type]

    yield run
    tracked = tracking._by_model.pop(Course, None)
    if tracked is not None:
        tracking._by_label.pop(tracked.label, None)
        uid = f"kit_audit.track.{tracked.label}"
        for signal in (pre_save, post_save, post_delete):
            signal.disconnect(sender=Course, dispatch_uid=uid)


def test_only_declared_fields_are_recorded(
    hanbit: Tenant, track_course: Callable[..., None]
) -> None:
    track_course(fields=["name"], label="course_t")
    with with_tenant(hanbit):
        math = Course.objects.create(name="수학")
        math.instructor = member(hanbit, "teacher")
        math.save()  # 선언하지 않은 열만 바뀜 → 기록 없음
        math.name = "수학 2"
        math.save()
    assert _changes("course_t.created") == [{"name": [None, "수학"]}]
    assert _changes("course_t.updated") == [{"name": ["수학", "수학 2"]}]


def test_track_without_fields_is_a_startup_error(track_course: Callable[..., None]) -> None:
    with pytest.raises(ImproperlyConfigured, match="fields"):
        track_course(label="course_t")
    with pytest.raises(ImproperlyConfigured, match="fields"):
        track_course(fields=[], label="course_t")


def test_exclude_outside_declared_fields_is_an_error(track_course: Callable[..., None]) -> None:
    with pytest.raises(ImproperlyConfigured, match="instructor"):
        track_course(fields=["name"], exclude=["instructor"], label="course_t")


def test_exclude_covering_all_fields_is_an_error(track_course: Callable[..., None]) -> None:
    with pytest.raises(ImproperlyConfigured, match="남는 열이 없다"):
        track_course(fields=["name"], exclude=["name"], label="course_t")
