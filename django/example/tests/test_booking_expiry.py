"""데모 시나리오 — 매일 02:00(서울) 학원마다 미결제 신청 만료.

신청(`requested`) 뒤 2일 넘게 확정(결제)되지 않은 예약을 학원마다 만료한다. 한 학원 실패가 다른
학원을 막지 않고, 다시 돌아도 같은 결과다. 실행은 `kit_jobs history` 로 본다.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from io import StringIO

import pytest
from booking.models import Booking, Course, Student
from django.core.management import call_command

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.core import worker
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.jobs.models import WHOLE, JobRun
from tests.shared_rows import shared_fixture

TWO_AM = datetime(2026, 3, 4, 17, 0, tzinfo=UTC)  # 서울 3월 5일 02:00
KEY = "booking.expire_unpaid"


@dataclass
class Academy:
    tenant: Tenant
    old: Booking  # 2.5일 전 신청 — 오늘 회차에 만료(어제 회차 기준으로는 2일 안)
    fresh: Booking  # 1일 전 신청 — 그대로
    confirmed: Booking  # 2.5일 전 신청·확정 — 그대로


def _academy(slug: str) -> Academy:
    tenant = Tenant.objects.create(slug=slug, name=f"{slug} 학원")
    with with_tenant(tenant):
        course = Course.objects.create(name="수학 1반")
        student = Student.objects.create(name="가상 학생 1", phone="01000000001")

        def booking(days: float, status: str = Booking.Status.REQUESTED) -> Booking:
            return Booking.objects.create(
                course=course,
                student=student,
                status=status,
                created_at=TWO_AM - timedelta(days=days),
            )

        return Academy(tenant, booking(2.5), booking(1), booking(2.5, Booking.Status.CONFIRMED))


def _build_academies() -> tuple[Academy, Academy]:
    """학원 둘과 첫 회차(01:59)를 모듈에서 한 번 만든다(`shared_rows.py`) — 시계는 시험마다."""
    pair = (_academy("hanbit"), _academy("dasom"))
    with use_clock(FixedClock(TWO_AM - timedelta(minutes=1))):
        worker.run_once("demo")  # 01:59 — 오늘 회차 전(어제 회차는 지금 만든 예약을 건드리지 않음)
    return pair


@contextmanager
def _enter_academies(pair: tuple[Academy, Academy]) -> Iterator[tuple[Academy, Academy]]:
    with use_clock(FixedClock(TWO_AM)):
        yield pair


academies = shared_fixture(_build_academies, _enter_academies, name="academies")


def _status(academy: Academy, booking: Booking) -> str:
    with with_tenant(academy.tenant):
        booking.refresh_from_db()
    return booking.status


def _today() -> JobRun:
    return JobRun.objects.get(key=KEY, run_slot=WHOLE, scheduled_for=TWO_AM)


def test_expires_unpaid_requests_in_every_academy(academies: tuple[Academy, Academy]) -> None:
    for _ in range(3):
        worker.run_once("demo")
    for academy in academies:
        assert _status(academy, academy.old) == "expired"
        assert _status(academy, academy.fresh) == "requested"
        assert _status(academy, academy.confirmed) == "confirmed"
    parent = _today()
    assert (parent.status, parent.output) == ("ok", "ok=2")
    assert sorted(parent.children.values_list("output", flat=True)) == ["expired=1"] * 2
    changed = AuditEvent.objects.filter(
        action="booking.updated", target_id__in=[str(a.old.pk) for a in academies]
    )
    assert changed.count() == 2


def test_rerun_expires_nothing_more(academies: tuple[Academy, Academy]) -> None:
    for _ in range(3):
        worker.run_once("demo")
    out = StringIO()
    with use_clock(FixedClock(TWO_AM + timedelta(minutes=1))):  # 손으로 한 회차 더
        call_command("kit_jobs", "run", KEY, stdout=out)
    assert out.getvalue().strip() == f"{KEY} ok ok=2"
    assert sorted(
        JobRun.objects.filter(key=KEY, parent__isnull=False)
        .exclude(parent__scheduled_for__lt=TWO_AM)
        .values_list("output", flat=True)
    ) == ["expired=0", "expired=0", "expired=1", "expired=1"]


def test_one_academy_failing_does_not_block_the_other(
    academies: tuple[Academy, Academy], monkeypatch: pytest.MonkeyPatch
) -> None:
    from booking import services

    original = services.expire_unpaid
    hanbit, dasom = academies

    def broken(cutoff: datetime) -> int:
        from sandcorp_kit.core.context import current_tenant

        if current_tenant().slug == "hanbit":
            raise RuntimeError("한빛 DB 오류")
        return original(cutoff)

    monkeypatch.setattr(services, "expire_unpaid", broken)
    for _ in range(3):
        worker.run_once("demo")
    assert _status(hanbit, hanbit.old) == "requested"
    assert _status(dasom, dasom.old) == "expired"
    parent = _today()
    assert (parent.status, parent.output) == ("failed", "failed=1 ok=1")
    out = StringIO()
    call_command("kit_jobs", "history", KEY, "--limit", "1", stdout=out)
    assert out.getvalue().strip() == f"{TWO_AM.isoformat()}\t{KEY}\tfailed\tfailed=1 ok=1"
