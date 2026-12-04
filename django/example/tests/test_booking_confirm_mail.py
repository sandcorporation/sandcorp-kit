"""데모 시나리오 — 원장이 예약을 확정하면 수강생에게 확정 메일이 1통 간다.

메일은 확정과 같은 트랜잭션에 Outbox 행으로 쌓이고 커밋 뒤 워커가 보낸다. 그래서
- 확정 요청을 처리한 프로세스가 커밋 직후 죽어도 다음 워커가 보낸다.
- SMTP 가 잠깐 끊기면 1분 뒤 재처리로 보내고, 메일은 1통뿐이다.
- 확정이 거부·롤백되면 메일도 없다.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime

from booking.models import Booking, Course, Student
from booking.notify import install_templates
from django.core import mail
from django.core.management import call_command
from django.test import Client

from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Membership, Outbox, Tenant
from sandcorp_kit.notify.models import Message
from tests.mail import failing_mail
from tests.people import login, member
from tests.shared_rows import shared_fixture

HANBIT = {"X-Tenant": "hanbit"}


@dataclass
class World:
    hanbit: Tenant
    booking: Booking
    manager: Client
    teacher: Client
    clock: FixedClock


@dataclass
class Rows:
    """모듈에서 한 번 만드는 DB 행(`shared_rows.py`) — 시계·로그인 `Client` 는 시험마다 만든다."""

    hanbit: Tenant
    booking: Booking
    manager: Membership
    teacher: Membership


def _build_world() -> Rows:
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛 수학학원")
    teacher = member(hanbit, "teacher", "staff")
    with with_tenant(hanbit):
        install_templates()
        booking = Booking.objects.create(
            course=Course.objects.create(name="수학 1반", instructor=teacher),
            student=Student.objects.create(
                name="가상 학생 김", phone="010-0000-1234", email="student@academy.test"
            ),
        )
    return Rows(hanbit, booking, member(hanbit, "manager", "admin"), teacher)


@contextmanager
def _enter_world(rows: Rows) -> Iterator[World]:
    fixed = FixedClock(datetime(2026, 3, 2, 9, 0, tzinfo=UTC))
    with use_clock(fixed):
        yield World(rows.hanbit, rows.booking, login(rows.manager), login(rows.teacher), fixed)


world = shared_fixture(_build_world, _enter_world, name="world")


def _confirm(client: Client, booking: Booking) -> int:
    response = client.patch(
        f"/api/bookings/{booking.pk}",
        {"status": "confirmed"},
        content_type="application/json",
        headers=HANBIT,
    )
    return response.status_code


def _worker() -> None:
    call_command("kit_worker", "--once", "--id", "next-worker", stdout=None)


def test_confirm_mail_survives_process_death_and_smtp_outage(world: World) -> None:
    assert _confirm(world.manager, world.booking) == 200
    # 확정을 처리한 프로세스는 커밋 직후 죽었다 — 아직 아무것도 나가지 않았고 행이 남았다.
    assert mail.outbox == []
    assert Outbox.objects.filter(status="pending").count() == 1

    with failing_mail([ConnectionResetError("SMTP 끊김")]):
        _worker()  # 다음 워커: SMTP 일시 장애
        assert mail.outbox == []
        _worker()  # 1분이 안 지났다 — 그대로
        assert mail.outbox == []
        world.clock.advance(60)
        _worker()
    assert len(mail.outbox) == 1
    sent = mail.outbox[0]
    assert sent.to == ["student@academy.test"]
    assert sent.subject == "[한빛 수학학원] 예약이 확정됐습니다"
    assert "수학 1반" in str(sent.body)
    with with_tenant(world.hanbit):
        message = Message.objects.get()
    assert (message.status, message.attempts) == ("accepted", 2)
    assert (message.related_type, message.related_id) == ("booking.booking", str(world.booking.pk))

    _worker()  # 더 돌아도 1통
    assert len(mail.outbox) == 1


def test_confirming_twice_sends_one_mail(world: World) -> None:
    assert _confirm(world.manager, world.booking) == 200
    with with_tenant(world.hanbit):
        Booking.objects.filter(pk=world.booking.pk).update(status="requested")
    assert _confirm(world.manager, world.booking) == 200
    _worker()
    assert len(mail.outbox) == 1


def test_denied_confirm_sends_nothing(world: World) -> None:
    assert _confirm(world.teacher, world.booking) == 403  # 강사는 확정 스코프가 없다
    _worker()
    assert mail.outbox == []
    assert not Outbox.objects.exists()
