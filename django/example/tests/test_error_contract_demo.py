"""데모 시나리오 — 데모 앱을 켠 채 키트 오류 코드가 경계마다 한 클래스에만 묶인다(kit_core.E101)."""

import pytest
from django.core.checks import run_checks

from sandcorp_kit.core.models import Tenant
from tests.people import login, member

pytestmark = pytest.mark.django_db


def test_demo_has_no_error_code_conflict() -> None:
    assert [m.id for m in run_checks() if m.id == "kit_core.E101"] == []


def test_demo_unknown_booking_answers_not_found_branch() -> None:
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛")
    client = login(member(hanbit, "owner", "staff"))

    response = client.get("/api/bookings/999999", headers={"X-Tenant": "hanbit"})

    assert response.status_code == 404
    assert response.json()["error"] == "not_found"
