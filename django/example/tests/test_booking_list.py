"""데모 시나리오 — 학원 직원이 예약 목록을 찾고 거른다.

학생 연락처는 `student.read_contact` 스코프(원장 역할)가 있을 때만 보이고 검색·필터·정렬에도 쓰인다.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

import pytest
from booking.models import Booking, Course, Student
from django.test import Client

from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Membership, Tenant
from tests.people import login, member
from tests.shared_rows import shared_fixture

pytestmark = pytest.mark.django_db

HANBIT = {"X-Tenant": "hanbit"}


@dataclass
class World:
    math: Course
    kim: Booking
    lee: Booking
    other_academy: Booking
    teacher: Client
    manager: Client


@dataclass
class Rows:
    """모듈에서 한 번 만드는 DB 행(`shared_rows.py`) — 로그인한 `Client` 는 시험마다 만든다."""

    math: Course
    kim: Booking
    lee: Booking
    other_academy: Booking
    teacher: Membership
    manager: Membership


def _build_world() -> Rows:
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛 수학학원")
    byeol = Tenant.objects.create(slug="byeol", name="별 수학학원")
    with with_tenant(hanbit):
        math = Course.objects.create(name="수학 1반")
        eng = Course.objects.create(name="영어 1반")
        kim = Student.objects.create(name="가상 학생 김", phone="010-0000-1234")
        lee = Student.objects.create(name="가상 학생 이", phone="010-0000-5678")
        kim_bk = Booking.objects.create(course=math, student=kim)
        lee_bk = Booking.objects.create(course=eng, student=lee, status="confirmed")
    with with_tenant(byeol):
        b_kim = Student.objects.create(name="가상 학생 김", phone="010-0000-1234")
        other = Booking.objects.create(course=Course.objects.create(name="수학"), student=b_kim)
    return Rows(
        math,
        kim_bk,
        lee_bk,
        other,
        teacher=member(hanbit, "teacher", "staff"),
        manager=member(hanbit, "manager", "admin"),
    )


@contextmanager
def _enter_world(rows: Rows) -> Iterator[World]:
    yield World(
        rows.math,
        rows.kim,
        rows.lee,
        rows.other_academy,
        teacher=login(rows.teacher),
        manager=login(rows.manager),
    )


world = shared_fixture(_build_world, _enter_world, name="world")


def _ids(response: object) -> list[int]:
    return [item["id"] for item in response.json()["items"]]  # type: ignore[attr-defined]


def test_teacher_lists_own_academy_without_contacts(world: World) -> None:
    response = world.teacher.get("/api/bookings", headers=HANBIT)

    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 2
    assert _ids(response) == [world.kim.pk, world.lee.pk]
    assert all("student__phone" not in item for item in body["items"])
    assert body["items"][0]["student__name"] == "가*****김"  # 개인정보 마스킹(M13)


def test_manager_sees_and_filters_contacts(world: World) -> None:
    listed = world.manager.get("/api/bookings", headers=HANBIT)
    filtered = world.manager.get(
        "/api/bookings", {"filter[student__phone]": "010-0000-5678"}, headers=HANBIT
    )
    searched = world.manager.get("/api/bookings", {"q": "0000-1234"}, headers=HANBIT)

    assert listed.json()["items"][0]["student__phone"] == "010-****-1234"
    assert _ids(filtered) == [world.lee.pk]
    assert _ids(searched) == [world.kim.pk]


def test_teacher_cannot_guess_phone_by_search(world: World) -> None:
    hit = world.teacher.get("/api/bookings", {"q": "0000-1234"}, headers=HANBIT)
    miss = world.teacher.get("/api/bookings", {"q": "0000-4321"}, headers=HANBIT)

    assert hit.json()["total"] == miss.json()["total"] == 0


def test_teacher_phone_filter_looks_like_unknown_field(world: World) -> None:
    hidden = world.teacher.get(
        "/api/bookings", {"filter[student__phone]": "010-0000-1234"}, headers=HANBIT
    )
    unknown = world.teacher.get("/api/bookings", {"filter[student__mail]": "x"}, headers=HANBIT)
    sort = world.teacher.get("/api/bookings", {"sort": "student__phone"}, headers=HANBIT)

    assert hidden.status_code == unknown.status_code == sort.status_code == 400
    assert hidden.json() == {
        "error": "invalid_filter",
        "message": unknown.json()["message"],
        "fields": {"filter[student__phone]": ["invalid_filter"]},
    }
    assert sort.json()["fields"] == {"sort": ["invalid_filter"]}


def test_filter_by_course_and_status_counts(world: World) -> None:
    by_course = world.teacher.get(
        "/api/bookings", {"filter[course]": str(world.math.pk)}, headers=HANBIT
    )
    counts = world.teacher.get("/api/bookings", {"group_by": "status"}, headers=HANBIT)

    assert _ids(by_course) == [world.kim.pk]
    assert counts.json() == {
        "groups": [
            {"key": {"status": "confirmed"}, "count": 1},
            {"key": {"status": "requested"}, "count": 1},
        ],
        "total": 2,
    }


def test_paging(world: World) -> None:
    second = world.teacher.get(
        "/api/bookings", {"sort": "-status", "page": "2", "page_size": "1"}, headers=HANBIT
    )

    assert second.json() == {
        "items": [second.json()["items"][0]],
        "total": 2,
        "page": 2,
        "page_size": 1,
    }
    assert _ids(second) == [world.lee.pk]


def test_detail_follows_the_same_field_rules(world: World) -> None:
    teacher = world.teacher.get(f"/api/bookings/{world.kim.pk}", headers=HANBIT)
    manager = world.manager.get(f"/api/bookings/{world.kim.pk}", headers=HANBIT)

    assert "student__phone" not in teacher.json()
    assert manager.json()["student__phone"] == "010-****-1234"
    assert all("access_code_hash" not in key for key in manager.json())


def test_anonymous_gets_error_format(world: World) -> None:
    response = Client().get("/api/bookings", headers=HANBIT)

    assert response.status_code == 401
    assert response.json() == {
        "error": "unauthenticated",
        "message": "로그인이 필요하다",
        "fields": {},
    }
