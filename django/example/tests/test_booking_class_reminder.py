"""데모 시나리오 — 확정된 수업의 전날 알림톡.

확정하면 수업 24시간 전으로 알림톡 1통이 Outbox 에 예약된다. 수업 시간을 옮기면 예약도
옮기고, 예약을 취소하면 알림도 취소된다. 알림톡이 실패로 끝나면 SMS 로 한 번 대신 보낸다.
"""

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import pytest
from booking import services
from booking.models import Booking, Course, Student
from booking.notify import CLASS_REMINDER, install_templates
from django.test import Client

from sandcorp_kit.core import worker
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Membership, Tenant
from sandcorp_kit.core.principal import SESSION_ISSUER, Principal
from sandcorp_kit.notify.channels import Delivery, FakeChannel, use_channels
from sandcorp_kit.notify.models import Message
from sandcorp_kit.perm.effective import membership_scopes
from tests.people import login, member

HANBIT = {"X-Tenant": "hanbit"}
NOW = datetime(2026, 3, 2, 0, 0, tzinfo=UTC)  # 서울 09:00
CLASS = datetime(2026, 3, 5, 9, 0, tzinfo=UTC)  # 서울 18:00


@dataclass
class World:
    hanbit: Tenant
    booking: Booking
    director: Membership
    clock: FixedClock
    kakao: FakeChannel


@pytest.fixture
def world(db: None) -> Iterator[World]:
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛 수학학원")
    director = member(hanbit, "director", "admin")
    with with_tenant(hanbit):
        install_templates()
        booking = Booking.objects.create(
            course=Course.objects.create(name="수학 1반", instructor=director),
            student=Student.objects.create(name="가상 학생 김", phone="01000001234"),
            starts_at=CLASS,
        )
    kakao = FakeChannel()
    with (
        use_clock(FixedClock(NOW)) as clock,
        use_channels({"alimtalk": kakao, "sms": kakao, "lms": kakao}),
    ):
        assert isinstance(clock, FixedClock)
        yield World(hanbit, booking, director, clock, kakao)


def _patch(world: World, status: str) -> int:
    client: Client = login(world.director)
    response = client.patch(
        f"/api/bookings/{world.booking.pk}",
        {"status": status},
        content_type="application/json",
        headers=HANBIT,
    )
    return response.status_code


def _move(world: World, starts_at: datetime | None) -> None:
    m = world.director
    principal = Principal(
        iss=SESSION_ISSUER,
        sub=str(m.user_id),
        kind="user",
        via="web",
        user_id=str(m.user_id),
        tenant_id=m.tenant_id,
        membership_id=m.pk,
        scopes=membership_scopes(m.pk),
    )
    with with_tenant(world.hanbit):
        services.update(principal, world.booking.pk, {"starts_at": starts_at})


def _reminders(world: World) -> list[Message]:
    with with_tenant(world.hanbit):
        return list(Message.objects.filter(template__key=CLASS_REMINDER).order_by("created_at"))


def _run_at(world: World, at: datetime) -> None:
    world.clock.at = at
    worker.run_once("demo")


def test_reminder_goes_out_the_day_before(world: World) -> None:
    assert _patch(world, "confirmed") == 200
    (reminder,) = _reminders(world)
    assert (reminder.channel, reminder.due_at, reminder.recipient) == (
        "alimtalk",
        CLASS - timedelta(days=1),
        "01000001234",
    )
    _run_at(world, CLASS - timedelta(days=1, minutes=1))
    assert [s for s in world.kakao.sent if s.channel == "alimtalk"] == []
    _run_at(world, CLASS - timedelta(days=1))
    alimtalk = [s for s in world.kakao.sent if s.channel == "alimtalk"]
    assert len(alimtalk) == 1
    assert alimtalk[0].body == "가상 학생 김 님, 내일 18:00 수학 1반 수업이 있습니다."


def test_moving_the_class_moves_the_reminder(world: World) -> None:
    assert _patch(world, "confirmed") == 200
    later = CLASS + timedelta(days=2)
    _move(world, later)
    (reminder,) = _reminders(world)
    assert reminder.due_at == later - timedelta(days=1)
    _run_at(world, CLASS - timedelta(days=1))
    assert not [s for s in world.kakao.sent if s.channel == "alimtalk"]
    _run_at(world, later - timedelta(days=1))
    assert len([s for s in world.kakao.sent if s.channel == "alimtalk"]) == 1


def test_cancelling_the_booking_cancels_the_reminder(world: World) -> None:
    assert _patch(world, "confirmed") == 200
    assert _patch(world, "cancelled") == 200
    (reminder,) = _reminders(world)
    assert reminder.status == "cancelled"
    _run_at(world, CLASS)
    assert not [s for s in world.kakao.sent if s.channel == "alimtalk"]


def test_failed_alimtalk_falls_back_to_sms_once(world: World) -> None:
    assert _patch(world, "confirmed") == 200
    sent_at = CLASS - timedelta(days=1)
    _run_at(world, sent_at)
    (alimtalk,) = [s for s in world.kakao.sent if s.channel == "alimtalk"]
    world.kakao.results[alimtalk.provider_id] = Delivery.FAILED
    _run_at(world, sent_at + timedelta(minutes=10))
    _run_at(world, sent_at + timedelta(minutes=10))
    sms = [s for s in world.kakao.sent if s.channel == "sms"]
    assert [s.body for s in sms] == ["가상 학생 김 님, 내일 18:00 수업이 있습니다."]
    _run_at(world, sent_at + timedelta(days=2))
    assert len([s for s in world.kakao.sent if s.channel == "sms"]) == 1
