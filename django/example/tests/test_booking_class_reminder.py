"""데모 시나리오 — 확정된 수업의 전날 알림톡.

확정하면 수업 24시간 전에 `send_class_reminder` 1회가 `schedule_at` 으로 쌓인다. 수업 시간을
옮기면 쌓인 호출을 바꾸고, 예약을 취소하면 호출도 취소된다. 알림톡이 실패로 끝나면 SMS 로 한 번
대신 보낸다.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from io import StringIO

import pytest
from booking import services
from booking.models import Booking, Course, Student
from booking.notify import CLASS_REMINDER, install_templates
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import Client

from sandcorp_kit.core import worker
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import NeedsHuman, Rejected
from sandcorp_kit.core.models import Membership, Outbox, Tenant
from sandcorp_kit.core.principal import SESSION_ISSUER, Principal
from sandcorp_kit.jobs import calls
from sandcorp_kit.notify import slots
from sandcorp_kit.notify.channels import Delivery
from sandcorp_kit.notify.fake import FakeChannel
from sandcorp_kit.notify.models import Message
from sandcorp_kit.perm.effective import membership_scopes
from tests.people import login, member
from tests.shared_rows import shared_fixture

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


def _build_world() -> World:
    """DB 행을 모듈에서 한 번 만든다(`shared_rows.py`) — 시계·채널은 시험마다 건다."""
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛 수학학원")
    director = member(hanbit, "director", "admin")
    with with_tenant(hanbit):
        install_templates()
        booking = Booking.objects.create(
            course=Course.objects.create(name="수학 1반", instructor=director),
            student=Student.objects.create(name="가상 학생 김", phone="01000001234"),
            starts_at=CLASS,
        )
    return World(hanbit, booking, director, FixedClock(NOW), FakeChannel())


@contextmanager
def _enter_world(world: World) -> Iterator[World]:
    world.kakao = FakeChannel()
    with (
        use_clock(FixedClock(NOW)) as clock,
        slots.channel.override({"alimtalk": world.kakao, "sms": world.kakao, "lms": world.kakao}),
    ):
        assert isinstance(clock, FixedClock)
        world.clock = clock
        yield world


world = shared_fixture(_build_world, _enter_world, name="world")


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


def _scheduled(world: World) -> list[Outbox]:
    with with_tenant(world.hanbit):
        return calls.pending(f"{CLASS_REMINDER}|{world.booking.pk}|")


def _alimtalk(world: World) -> list[str]:
    return [s.body for s in world.kakao.sent if s.channel == "alimtalk"]


def _run_at(world: World, at: datetime) -> None:
    world.clock.at = at
    worker.run_once("demo")


def test_reminder_goes_out_the_day_before(world: World) -> None:
    assert _patch(world, "confirmed") == 200
    (call,) = _scheduled(world)
    assert (call.due_at, call.tenant_id, call.payload["func"]) == (
        CLASS - timedelta(days=1),
        world.hanbit.pk,
        calls.task_path(services.send_class_reminder),
    )
    _run_at(world, CLASS - timedelta(days=1, minutes=1))
    assert _alimtalk(world) == []
    _run_at(world, CLASS - timedelta(days=1))
    _run_at(world, CLASS - timedelta(days=1))
    assert _alimtalk(world) == ["가상 학생 김 님, 내일 18:00 수학 1반 수업이 있습니다."]
    (reminder,) = _reminders(world)
    assert reminder.recipient == "+821000001234"  # canonical(M0.2 ⑥)


def test_reminder_retry_with_other_shape_keeps_one_row(world: World) -> None:
    """학생 번호를 하이픈 모양으로 고친 뒤 같은 알림을 다시 불러도 행은 하나(M0.2 ⑥)."""
    assert _patch(world, "confirmed") == 200
    _run_at(world, CLASS - timedelta(days=1))
    _run_at(world, CLASS - timedelta(days=1))
    with with_tenant(world.hanbit):
        Student.objects.filter(pk=world.booking.student_id).update(phone="010-0000-1234")
        services.send_class_reminder(world.booking.pk, CLASS.isoformat())
    _run_at(world, CLASS - timedelta(days=1))
    (reminder,) = _reminders(world)
    assert reminder.recipient == "+821000001234"
    assert len(_alimtalk(world)) == 1


def test_moving_the_class_moves_the_reminder(world: World) -> None:
    assert _patch(world, "confirmed") == 200
    later = CLASS + timedelta(days=2)
    _move(world, later)
    (call,) = _scheduled(world)
    assert call.due_at == later - timedelta(days=1)
    _move(world, later)  # 같은 시간이면 그대로
    assert [c.pk for c in _scheduled(world)] == [call.pk]
    _run_at(world, CLASS - timedelta(days=1))
    assert _alimtalk(world) == []
    _run_at(world, later - timedelta(days=1))
    _run_at(world, later - timedelta(days=1))
    assert len(_alimtalk(world)) == 1


def test_cancelling_the_booking_cancels_the_reminder(world: World) -> None:
    assert _patch(world, "confirmed") == 200
    (call,) = _scheduled(world)
    assert _patch(world, "cancelled") == 200
    assert _scheduled(world) == []
    call.refresh_from_db()
    assert (call.status, call.last_error) == ("done", "cancelled")
    _run_at(world, CLASS)
    assert _alimtalk(world) == []
    assert _patch(world, "confirmed") == 200  # 다시 확정하면 새로 1회
    assert len(_scheduled(world)) == 1


def test_reminder_rechecks_the_booking_when_it_fires(world: World) -> None:
    """호출이 쌓인 뒤 상태가 키트 밖에서 바뀌어도(취소 동기화 누락) 부를 때 다시 본다."""
    assert _patch(world, "confirmed") == 200
    with with_tenant(world.hanbit):
        Booking.objects.filter(pk=world.booking.pk).update(status="cancelled")
    _run_at(world, CLASS - timedelta(days=1))
    assert _alimtalk(world) == []
    assert _reminders(world) == []


def test_failed_alimtalk_falls_back_to_sms_once(world: World) -> None:
    assert _patch(world, "confirmed") == 200
    sent_at = CLASS - timedelta(days=1)
    _run_at(world, sent_at)
    _run_at(world, sent_at)
    (alimtalk,) = [s for s in world.kakao.sent if s.channel == "alimtalk"]
    world.kakao.results[alimtalk.provider_id] = Delivery.FAILED
    _run_at(world, sent_at + timedelta(minutes=10))
    _run_at(world, sent_at + timedelta(minutes=10))
    sms = [s for s in world.kakao.sent if s.channel == "sms"]
    assert [s.body for s in sms] == ["가상 학생 김 님, 내일 18:00 수업이 있습니다."]
    _run_at(world, sent_at + timedelta(days=2))
    assert len([s for s in world.kakao.sent if s.channel == "sms"]) == 1


@pytest.mark.parametrize(
    ("error", "status", "sms"),
    [
        (NeedsHuman("응답 없음"), "unknown", 0),  # 보냈는지 모름 — 사람 확인, 대체 문자 없음
        (Rejected("없는 번호"), "failed", 1),  # 최종 실패 — 대체 문자 한 번
    ],
)
def test_reminder_send_error_decides_fallback(
    world: World, error: Exception, status: str, sms: int
) -> None:
    assert _patch(world, "confirmed") == 200
    world.kakao.fail.append(error)
    _run_at(world, CLASS - timedelta(days=1))  # 예약 호출 → 알림 쌓임
    _run_at(world, CLASS - timedelta(days=1))  # 알림톡 보내기 → 오류
    _run_at(world, CLASS - timedelta(hours=23))  # 대체 문자(있으면)
    (reminder,) = [m for m in _reminders(world) if m.fallback_of_id is None]
    assert reminder.status == status
    assert [s.channel for s in world.kakao.sent] == ["sms"] * sms


def test_dead_reminder_is_requeued_by_operator(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """알림 호출이 거부로 dead → 운영자가 고친 뒤 `kit_outbox requeue` → 다시 보낸다."""
    assert _patch(world, "confirmed") == 200
    (call,) = _scheduled(world)
    path = calls.task_path(services.send_class_reminder)
    real = calls._tasks[path]

    def refuse(**kwargs: object) -> None:
        raise Rejected("템플릿 승인 대기")

    monkeypatch.setitem(calls._tasks, path, refuse)
    _run_at(world, CLASS - timedelta(days=1))
    call.refresh_from_db()
    assert (call.status, call.attempts) == (Outbox.Status.DEAD, 1)

    monkeypatch.setitem(calls._tasks, path, real)
    out = StringIO()
    call_command("kit_outbox", "requeue", call.pk, stdout=out)
    assert "pending max_attempts=9" in out.getvalue()
    _run_at(world, CLASS - timedelta(days=1))
    _run_at(world, CLASS - timedelta(days=1))
    call.refresh_from_db()
    assert (call.status, call.attempts) == (Outbox.Status.DONE, 2)
    assert _alimtalk(world) == ["가상 학생 김 님, 내일 18:00 수학 1반 수업이 있습니다."]

    with pytest.raises(CommandError):
        call_command("kit_outbox", "requeue", call.pk, stdout=StringIO())
