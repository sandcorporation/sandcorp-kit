"""데모 시나리오 — 담당 강사만 자기 수업의 예약을 고친다(객체 규칙 `booking.rules.OwnCourseOnly`).

원장(`booking.*` ⊇ `booking.update_any`)은 모든 예약을 고친다. 담당이 아닌 강사의 수정은
403 `insufficient_scope` + 보안 기록(`meta.reason = "rule"`).
"""

from dataclasses import dataclass

import pytest
from booking.models import UPDATE_BOOKING, Booking, Course, Student
from django.test import Client

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Membership, Tenant
from sandcorp_kit.core.principal import SESSION_ISSUER, Principal
from sandcorp_kit.perm.check import check, filter
from sandcorp_kit.perm.effective import membership_scopes
from tests.people import login, member

pytestmark = pytest.mark.django_db

HANBIT = {"X-Tenant": "hanbit"}


@dataclass
class Academy:
    math: Booking
    english: Booking
    director: Membership
    kim: Membership
    lee: Membership


@pytest.fixture
def academy() -> Academy:
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛 수학학원")
    kim, lee = member(hanbit, "kim", "staff"), member(hanbit, "lee", "staff")
    with with_tenant(hanbit):
        student = Student.objects.create(name="가상 학생", phone="010-0000-0001")
        math = Course.objects.create(name="수학 1반", instructor=kim)
        english = Course.objects.create(name="영어 1반", instructor=lee)
        on_math = Booking.objects.create(course=math, student=student)
        on_english = Booking.objects.create(course=english, student=student)
    return Academy(
        on_math, on_english, director=member(hanbit, "director", "admin"), kim=kim, lee=lee
    )


def _patch(client: Client, booking: Booking, rid: str) -> tuple[int, str]:
    response = client.patch(
        f"/api/bookings/{booking.pk}",
        {"memo": "창가 자리"},
        content_type="application/json",
        headers={**HANBIT, "X-Request-ID": rid},
    )
    return response.status_code, response.json().get("error", "")


def test_teacher_edits_only_own_course(academy: Academy) -> None:
    kim = login(academy.kim)

    assert _patch(kim, academy.math, "kim-own") == (200, "")
    assert _patch(kim, academy.english, "kim-other") == (403, "insufficient_scope")
    event = AuditEvent.objects.get(request_id="kim-other", kind="security")
    assert (event.action, event.meta["reason"]) == (UPDATE_BOOKING, "rule")
    assert event.target_id == str(academy.english.pk)
    with with_tenant(academy.english.tenant):
        assert Booking.objects.get(pk=academy.english.pk).memo == ""

    # 다른 수업으로 옮기기도 같은 규칙이다.
    response = kim.post(
        f"/api/bookings/{academy.english.pk}/course",
        {"course_id": academy.math.course_id},
        content_type="application/json",
        headers=HANBIT,
    )
    assert response.status_code == 403


def test_director_edits_any_booking(academy: Academy) -> None:
    director = login(academy.director)
    assert _patch(director, academy.math, "d-1") == (200, "")
    assert _patch(director, academy.english, "d-2") == (200, "")


def test_editable_bookings_match_rule(academy: Academy) -> None:
    """`filter` 와 `check` 가 강사·원장 모두에서 같은 예약을 고를 수 있다고 본다."""
    for m in (academy.kim, academy.lee, academy.director):
        p = Principal(
            iss=SESSION_ISSUER,
            sub=str(m.user_id),
            kind="user",
            via="web",
            user_id=str(m.user_id),
            tenant_id=m.tenant_id,
            membership_id=m.pk,
            scopes=membership_scopes(m.pk),
        )
        with with_tenant(academy.math.tenant):
            editable = set(filter(p, UPDATE_BOOKING, Booking.objects.all()))
            assert editable == {b for b in Booking.objects.all() if check(p, UPDATE_BOOKING, b)}
    assert editable == {academy.math, academy.english}  # 원장


def test_teacher_cannot_move_booking_into_other_course(academy: Academy) -> None:
    """옮길 수업에도 객체 규칙 — 김 강사가 자기 예약을 이 강사 수업으로 못 옮긴다(#67-3)."""
    english = academy.english.course
    response = login(academy.kim).post(
        f"/api/bookings/{academy.math.pk}/course",
        {"course_id": english.pk},
        content_type="application/json",
        headers={**HANBIT, "X-Request-ID": "req-move"},
    )
    assert (response.status_code, response.json()["error"]) == (403, "insufficient_scope")
    academy.math.refresh_from_db()
    assert academy.math.course.name == "수학 1반"
    director = login(academy.director).post(
        f"/api/bookings/{academy.math.pk}/course",
        {"course_id": english.pk},
        content_type="application/json",
        headers=HANBIT,
    )
    assert director.status_code == 200
