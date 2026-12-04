"""데모 시나리오 — 두 학원이 한 서버에서 예약을 나눠 쓰고 서로의 행에 닿지 못한다."""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

import pytest
from booking.models import Booking, Course, Student
from django.test import Client, override_settings

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.core.context import default_tenant, with_tenant
from sandcorp_kit.core.errors import InvalidArgs
from sandcorp_kit.core.models import Membership, Tenant
from tests.people import login, member
from tests.shared_rows import shared_fixture

pytestmark = pytest.mark.django_db


@dataclass
class Academy:
    tenant: Tenant
    course: Course
    other_course: Course
    booking: Booking


def _academy(slug: str) -> Academy:
    tenant = Tenant.objects.create(slug=slug, name=f"{slug} 수학학원")
    with with_tenant(tenant):
        course = Course.objects.create(name="수학 1반")
        other = Course.objects.create(name="수학 2반")
        student = Student.objects.create(name="가상 학생", phone="010-0000-0001")
        booking = Booking.objects.create(course=course, student=student)
    return Academy(tenant, course, other, booking)


def _build_world() -> tuple[Academy, Academy, Membership]:
    hanbit, other = _academy("hanbit"), _academy("byeol")
    membership = member(hanbit.tenant, "staff", "staff")
    with with_tenant(hanbit.tenant):
        for course in (hanbit.course, hanbit.other_course):  # 옮기기는 두 수업 다 담당이어야
            course.instructor = membership
            course.save(update_fields=["instructor"])
    return hanbit, other, membership


@contextmanager
def _enter_world(
    rows: tuple[Academy, Academy, Membership],
) -> Iterator[tuple[Academy, Academy, Client]]:
    hanbit, other, membership = rows
    yield hanbit, other, login(membership)


world = shared_fixture(_build_world, _enter_world, name="world")


def test_staff_reads_own_academy_booking(world: tuple[Academy, Academy, Client]) -> None:
    hanbit, _, client = world

    response = client.get(f"/api/bookings/{hanbit.booking.pk}", headers={"X-Tenant": "hanbit"})

    assert response.status_code == 200
    assert response.json()["course"] == hanbit.course.pk


def test_subdomain_selects_the_academy(world: tuple[Academy, Academy, Client]) -> None:
    hanbit, _, client = world

    response = client.get(f"/api/bookings/{hanbit.booking.pk}", HTTP_HOST="hanbit.academy.test")

    assert response.status_code == 200


def test_other_academy_booking_is_not_found(world: tuple[Academy, Academy, Client]) -> None:
    _, other, client = world

    response = client.get(f"/api/bookings/{other.booking.pk}", headers={"X-Tenant": "hanbit"})

    assert response.status_code == 404
    assert response.json()["error"] == "not_found"


def test_moving_booking_to_other_academy_course_is_refused(
    world: tuple[Academy, Academy, Client],
) -> None:
    hanbit, other, client = world
    url = f"/api/bookings/{hanbit.booking.pk}/course"

    refused = client.post(
        url, {"course_id": other.course.pk}, "application/json", headers={"X-Tenant": "hanbit"}
    )
    moved = client.post(
        url,
        {"course_id": hanbit.other_course.pk},
        "application/json",
        headers={"X-Tenant": "hanbit"},
    )

    assert refused.status_code == 404
    assert moved.status_code == 200
    assert Booking._base_manager.get(pk=hanbit.booking.pk).course_id == hanbit.other_course.pk


def test_staff_cannot_enter_academy_without_membership(
    world: tuple[Academy, Academy, Client],
) -> None:
    _, other, client = world

    response = client.get(f"/api/bookings/{other.booking.pk}", headers={"X-Tenant": "byeol"})

    assert response.status_code == 403
    assert response.json()["error"] == "tenant_forbidden"


def test_disabled_membership_is_refused(world: tuple[Academy, Academy, Client]) -> None:
    hanbit, _, client = world
    Membership.objects.filter(tenant=hanbit.tenant).update(status="disabled")

    response = client.get(f"/api/bookings/{hanbit.booking.pk}", headers={"X-Tenant": "hanbit"})

    assert response.status_code == 403


def test_header_and_subdomain_disagree(world: tuple[Academy, Academy, Client]) -> None:
    hanbit, _, client = world

    response = client.get(
        f"/api/bookings/{hanbit.booking.pk}",
        headers={"X-Tenant": "byeol"},
        HTTP_HOST="hanbit.academy.test",
    )

    assert response.status_code == 400
    assert response.json()["error"] == "tenant_mismatch"


def test_request_without_academy_is_refused(world: tuple[Academy, Academy, Client]) -> None:
    hanbit, _, client = world

    response = client.get(f"/api/bookings/{hanbit.booking.pk}")

    assert response.status_code == 400
    assert response.json()["error"] == "tenant_required"


@override_settings(SANDCORP_KIT={"TENANCY": "single"})
def test_single_academy_needs_no_tenant_header() -> None:
    client = login(member(default_tenant(), "owner", "staff"))
    course = Course.objects.create(name="수학 1반")
    student = Student.objects.create(name="가상 학생", phone="010-0000-0001")
    booking = Booking.objects.create(course=course, student=student)

    response = client.get(f"/api/bookings/{booking.pk}")

    assert response.status_code == 200
    assert booking.tenant.slug == "default"


def test_operator_counts_all_academies_with_unscoped_reason(
    world: tuple[Academy, Academy, Client],
) -> None:
    """운영자 월말 집계는 `unscoped(reason=…)` 로만 두 학원을 함께 본다 — 감사에 까닭(#63)."""
    hanbit, other, _ = world
    with pytest.raises(InvalidArgs):
        Booking.unscoped(reason=" ")
    assert not AuditEvent.objects.filter(action="core.unscoped").exists()

    every = Booking.unscoped(reason="월말 운영 집계")
    assert set(every.values_list("pk", flat=True)) == {hanbit.booking.pk, other.booking.pk}
    event = AuditEvent.objects.get(action="core.unscoped")
    assert (event.target_type, event.meta) == ("booking.booking", {"reason": "월말 운영 집계"})
    with with_tenant(hanbit.tenant):  # 평소 길은 그대로 한 학원
        assert list(Booking.objects.values_list("pk", flat=True)) == [hanbit.booking.pk]
