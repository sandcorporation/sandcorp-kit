"""데모 시나리오 — 예약 확정 메일이 Slot `notify.channel` 해석으로 돈다(M0.1 X01).

- 공개 데모(`DEMO_MODE=1`): 모든 채널이 fake — 메일은 나가지 않고 메시지는 받아들여진다.
- `DEMO_MODE=1` 인데 email 을 smtp 로 묶음: check 오류, check 를 건너뛰어도 워커가 거부
  (SMTP 연결 0).
- 「fake 허용」 없이 fake: `DEBUG=True` 여도 check 오류·워커 거부.
- 솔라피 계정마다 발신번호: 빠진 계정만 `kit_notify.E001`.
"""

import io
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

import pytest
from booking.models import Booking, Course, Student
from booking.notify import install_templates
from django.conf import settings
from django.core import checks, mail
from django.core.management import call_command
from django.test import Client, override_settings

from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Outbox, Tenant
from sandcorp_kit.notify.models import Message
from tests.people import member, staff
from tests.smtp import Server, scripted_smtp

HANBIT = {"X-Tenant": "hanbit"}
FAKE_ALL = dict.fromkeys(("email", "sms", "lms", "alimtalk"), "fake")


def kit(**changes: Any) -> dict[str, Any]:  # Any: 설정
    return {**settings.SANDCORP_KIT, **changes}


@dataclass
class World:
    hanbit: Tenant
    booking: Booking
    manager: Client


@pytest.fixture
def world(db: None) -> World:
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
    return World(hanbit, booking, staff(hanbit, "manager", "admin"))


@pytest.fixture
def smtp(monkeypatch: pytest.MonkeyPatch) -> Iterator[Server]:
    with scripted_smtp(monkeypatch) as server:
        yield server


def _confirm(world: World) -> None:
    response = world.manager.patch(
        f"/api/bookings/{world.booking.pk}",
        {"status": "confirmed"},
        content_type="application/json",
        headers=HANBIT,
    )
    assert response.status_code == 200  # 확정은 된다 — 메일은 커밋 뒤 워커 몫


def _worker() -> None:
    call_command("kit_worker", "--once", stdout=io.StringIO())


def _message(world: World) -> Message:
    with with_tenant(world.hanbit):
        return Message.objects.get()


def _slot_ids() -> set[str]:
    from sandcorp_kit.core.checks import check_slots

    return {str(m.id) for m in check_slots()}


def test_public_demo_sends_through_fake(world: World, smtp: Server) -> None:
    with override_settings(SANDCORP_KIT=kit(DEMO_MODE=True, SLOTS={"notify.channel": FAKE_ALL})):
        assert _slot_ids() == set()
        _confirm(world)
        _worker()
        out = io.StringIO()
        call_command("kit_slots", "list", stdout=out)
    assert _message(world).status == "accepted"
    assert (mail.outbox, smtp.timeouts) == ([], [])
    assert "notify.channel\temail\tfake\tdefault\tsettings\ttrue" in out.getvalue()


def test_demo_mode_with_smtp_is_refused_everywhere(world: World, smtp: Server) -> None:
    bound = {"notify.channel": {**FAKE_ALL, "email": "smtp"}}
    with override_settings(SANDCORP_KIT=kit(DEMO_MODE=True, SLOTS=bound)):
        assert "kit_core.E152" in _slot_ids()
        _confirm(world)  # check 를 건너뛴 기동이라도
        _worker()
    message = _message(world)
    assert (message.status, "DemoModeViolation" in message.error) == ("failed", True)
    assert Outbox.objects.get().status == "dead"
    assert (mail.outbox, smtp.timeouts) == ([], [])


def test_fake_without_allowance_is_refused_even_in_debug(world: World, smtp: Server) -> None:
    changes = {"TESTING": False, "ALLOW_FAKE": False, "SLOTS": {"notify.channel": FAKE_ALL}}
    with override_settings(SANDCORP_KIT=kit(**changes), DEBUG=True):
        assert "kit_core.E152" in _slot_ids()
        _confirm(world)
        _worker()
    message = _message(world)
    assert (message.status, "FakeNotAllowed" in message.error) == ("failed", True)
    assert (mail.outbox, smtp.timeouts) == ([], [])


def test_allow_fake_lets_development_run(world: World, smtp: Server) -> None:
    changes = {"TESTING": False, "ALLOW_FAKE": True, "SLOTS": {"notify.channel": FAKE_ALL}}
    with override_settings(SANDCORP_KIT=kit(**changes)):
        assert _slot_ids() == set()
        _confirm(world)
        _worker()
    assert _message(world).status == "accepted"


def _sender_errors() -> list[str]:
    from sandcorp_kit.notify.checks import check_sender

    return [m.msg for m in check_sender(None) if isinstance(m, checks.CheckMessage)]


def test_sender_is_checked_per_account() -> None:
    accounts = {
        "main": {
            "ID": "solapi-main",
            "TENANTS": "*",
            "OPTIONS": {"API_KEY": "k", "API_SECRET": "s", "SENDER": "0200000000"},
        },
        "branch": {
            "ID": "solapi-branch",
            "TENANTS": "*",
            "OPTIONS": {"API_KEY": "k", "API_SECRET": "s"},
        },
    }
    bound = {
        "sms": {"adapter": "solapi", "account": "branch"},
        "lms": {"adapter": "solapi", "account": "main"},
    }
    adapters = {"notify.channel": {"solapi": accounts}}
    with override_settings(SANDCORP_KIT=kit(SLOTS={"notify.channel": bound}, ADAPTERS=adapters)):
        errors = _sender_errors()
    assert len(errors) == 1 and "solapi/branch" in errors[0]


@pytest.mark.parametrize("bound", [FAKE_ALL, {"email": "smtp", "sms": "fake", "lms": "fake"}])
def test_sender_not_needed_for_fake_or_smtp(bound: dict[str, str]) -> None:
    with override_settings(SANDCORP_KIT=kit(SLOTS={"notify.channel": bound})):
        assert _sender_errors() == []
