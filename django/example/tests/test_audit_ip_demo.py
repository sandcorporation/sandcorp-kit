"""데모 시나리오 — 프록시 뒤 학원 서버에서 원장의 예약 수정이 감사에 남는 IP.

프록시(`10.0.0.0/8`)가 건넨 `X-Forwarded-For` 의 오른쪽 주소가 학원 컴퓨터다. 저장 형식을 줄이면
감사 행에는 줄어든 값만 있고, 학원마다 행이 따로 쌓이며, 해시 사슬이 이어진다.
"""

from typing import Any

import pytest
from booking.models import Booking, Course, Student
from django.test import Client, override_settings

from sandcorp_kit.audit import chain
from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Tenant
from tests.people import login, member

pytestmark = pytest.mark.django_db

OFFICE = "198.51.100.77"
PROXY = "10.1.2.3"


def _kit(settings: Any, **audit: object) -> Any:  # Any: pytest-django settings·override 문맥
    kit = {**settings.SANDCORP_KIT}
    return override_settings(SANDCORP_KIT={**kit, "AUDIT": {**kit["AUDIT"], **audit}})


def _edit(tenant: Tenant, memo: str) -> None:
    director = member(tenant, f"director-{tenant.slug}", "admin")
    with with_tenant(tenant):
        booking = Booking.objects.create(
            course=Course.objects.create(name="수학 1반"),
            student=Student.objects.create(name="가상 학생", phone="010-0000-0001"),
        )
    client: Client = login(director)
    headers = {
        "X-Tenant": tenant.slug,
        "X-Forwarded-For": f"203.0.113.9, {OFFICE}",  # 왼쪽은 클라이언트가 붙인 위조값
        "X-Request-ID": f"edit-{tenant.slug}",
    }
    response = client.patch(
        f"/api/bookings/{booking.pk}",
        {"memo": memo},
        content_type="application/json",
        headers=headers,
        REMOTE_ADDR=PROXY,
    )
    assert response.status_code == 200, response.content


@pytest.mark.parametrize("mode", ["raw", "truncate", "hash", "omit"])
def test_booking_edit_keeps_only_the_reduced_office_address(settings: Any, mode: str) -> None:
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛 수학학원")
    other = Tenant.objects.create(slug="other", name="다른 학원")
    with _kit(settings, TRUSTED_PROXIES=["10.0.0.0/8"], IP_STORAGE=mode):
        _edit(hanbit, "창가 자리")
        _edit(other, "앞자리")
    rows = AuditEvent.objects.filter(action="booking.updated")
    mine = {t.slug: [r for r in rows if r.tenant_id == t.pk] for t in (hanbit, other)}
    assert all(mine.values())  # 학원마다 행이 따로 쌓인다
    ips = {r.ip for r in rows}
    if mode == "raw":
        assert ips == {OFFICE}
    elif mode == "truncate":
        assert ips == {"198.51.100.0"}
    elif mode == "omit":
        assert ips == {""}
    else:
        assert len(ips) == 1
        (hashed,) = ips
        assert len(hashed) == 32
        assert OFFICE not in hashed
    assert all(PROXY not in r.ip and "203.0.113" not in r.ip for r in AuditEvent.objects.all())
    assert all(broken is None for _, _, broken in chain.verify())
