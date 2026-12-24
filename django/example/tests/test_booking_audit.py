"""데모 시나리오 — 직원이 예약을 고치면 `GET /kit/audit/booking/<id>/` 타임라인에 남는다.

확정 스코프 없이 확정하려 하면 403, 같이 보낸 메모 수정도 롤백되고 거부는 보안 기록에 남는다.
보관 기간이 지난 기록은 `kit_audit_purge` 가 지우고 타임라인에서 빠진다.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import timedelta
from io import StringIO
from typing import cast

import pytest
from booking.models import Booking, Course, Student
from django.conf import settings
from django.core.management import call_command
from django.db import connection
from django.test import Client, override_settings

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Membership, Tenant
from tests.people import login, member
from tests.shared_rows import shared_fixture

HANBIT = {"X-Tenant": "hanbit"}


@dataclass
class World:
    hanbit: Tenant
    booking: Booking
    teacher: Client
    manager: Client
    outsider: Client


@dataclass
class Rows:
    """모듈에서 한 번 만드는 DB 행(`shared_rows.py`) — 로그인한 `Client` 는 시험마다 만든다."""

    hanbit: Tenant
    booking: Booking
    teacher: Membership
    manager: Membership
    outsider: Membership


def _build_world() -> Rows:
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛 수학학원")
    byeol = Tenant.objects.create(slug="byeol", name="별 수학학원")
    teacher = member(hanbit, "teacher", "staff")
    with with_tenant(hanbit):
        booking = Booking.objects.create(
            course=Course.objects.create(name="수학 1반", instructor=teacher),
            student=Student.objects.create(name="가상 학생 김", phone="010-0000-1234"),
        )
    return Rows(
        hanbit,
        booking,
        teacher=teacher,
        manager=member(hanbit, "manager", "admin"),
        outsider=member(byeol, "outsider", "staff"),
    )


@contextmanager
def _enter_world(rows: Rows) -> Iterator[World]:
    yield World(
        rows.hanbit,
        rows.booking,
        teacher=login(rows.teacher),
        manager=login(rows.manager),
        outsider=login(rows.outsider),
    )


world = shared_fixture(_build_world, _enter_world, name="world")


def _patch(client: Client, booking: Booking, body: dict[str, str], rid: str) -> object:
    return client.patch(
        f"/api/bookings/{booking.pk}",
        body,
        content_type="application/json",
        headers={**HANBIT, "X-Request-ID": rid},
    )


def _timeline(client: Client, booking: Booking, tenant: str = "hanbit") -> list[dict[str, object]]:
    response = client.get(f"/kit/audit/booking/{booking.pk}/", headers={"X-Tenant": tenant})
    assert response.status_code == 200, response.content
    items: list[dict[str, object]] = response.json()["items"]
    return items


@pytest.mark.django_db
def test_edit_shows_up_in_timeline(world: World) -> None:
    response = _patch(world.teacher, world.booking, {"memo": "창가 자리"}, "req-edit")
    assert response.status_code == 200  # type: ignore[attr-defined]
    assert response["X-Request-ID"] == "req-edit"  # type: ignore[index]

    items = _timeline(world.manager, world.booking)
    assert [i["action"] for i in items] == ["booking.created", "booking.updated"]
    edit = items[1]
    assert edit["changes"] == {"memo": ["", "창가 자리"]}
    assert edit["actor"] == {"sub": edit["actor"]["sub"], "kind": "user", "display": "teacher"}  # type: ignore[index]
    assert edit["via"] == "web"
    assert AuditEvent.objects.get(action="booking.updated").request_id == "req-edit"


@pytest.mark.django_db
def test_timeline_carries_human_labels_and_values(world: World) -> None:
    """V1 — 필드는 verbose_name, 값은 선택지 라벨·연결 객체 이름, 동작은 사람 말."""
    items = _timeline(world.manager, world.booking)
    assert items[0]["action_label"] == "예약 등록"
    created = cast(dict[str, dict[str, object]], items[0])
    assert created["labels"]["status"] == "상태"
    assert created["labels"]["course"] == "수업"
    assert created["shown"]["status"] == [None, "신청"]
    assert created["shown"]["course"] == [None, "수학 1반"]
    assert created["shown"]["student"] == [None, "가*****김"]  # 목록 머리와 같은 마스킹
    assert created["changes"]["course"] == [None, world.booking.course_id]


@pytest.mark.django_db
def test_timeline_shows_tag_label_not_code(world: World) -> None:
    """V1 — AI 분류 값도 선택지 라벨(`other` → 「기타」)."""
    with with_tenant(world.hanbit):
        world.booking.tag = Booking.Tag.OTHER
        world.booking.save(update_fields=["tag"])
    tagged = cast(dict[str, dict[str, object]], _timeline(world.manager, world.booking)[-1])
    assert tagged["labels"]["tag"] == "분류"
    assert tagged["shown"]["tag"] == [None, "기타"]


@pytest.mark.django_db
def test_confirm_without_scope_is_denied_and_rolls_back_memo(world: World) -> None:
    body = {"memo": "확정 부탁", "status": "confirmed"}
    response = _patch(world.teacher, world.booking, body, "req-deny")
    assert response.status_code == 403  # type: ignore[attr-defined]
    assert response.json()["error"] == "insufficient_scope"  # type: ignore[attr-defined]

    world.booking.refresh_from_db()
    assert (world.booking.memo, world.booking.status) == ("", "requested")
    assert [i["action"] for i in _timeline(world.manager, world.booking)] == ["booking.created"]

    response = _patch(world.manager, world.booking, body, "req-ok")
    assert response.status_code == 200  # type: ignore[attr-defined]
    last = _timeline(world.manager, world.booking)[-1]
    assert last["changes"] == {"status": ["requested", "confirmed"]}


@pytest.mark.skipif(connection.vendor == "sqlite", reason="SQLite 는 보안 기록을 같은 연결에 쓴다")
@pytest.mark.django_db(transaction=True)
def test_rolled_back_denial_stays_in_security_log(world: World) -> None:
    body = {"memo": "확정 부탁", "status": "confirmed"}
    assert _patch(world.teacher, world.booking, body, "req-sec").status_code == 403  # type: ignore[attr-defined]

    # 서비스의 `deny` 와 응답 때의 기록이 합쳐져 1건, 롤백된 메모 수정은 0건.
    rows = list(AuditEvent.objects.filter(request_id="req-sec"))
    assert len(rows) == 1
    denied = rows[0]
    assert (denied.kind, denied.action, denied.result) == ("security", "booking.confirm", "denied")
    assert (denied.target_type, denied.target_id) == ("booking", str(world.booking.pk))
    assert (denied.tenant_id, denied.actor_display) == (world.hanbit.pk, "teacher")


@pytest.mark.django_db
def test_tenant_mismatch_is_recorded_without_tenant(world: World) -> None:
    response = world.teacher.get(
        "/api/bookings",
        headers={"X-Tenant": "hanbit", "X-Request-ID": "req-mix"},
        HTTP_HOST="byeol.academy.test",
    )
    assert response.status_code == 400
    event = AuditEvent.objects.get(request_id="req-mix")
    assert (event.kind, event.action, event.meta["reason"]) == (
        "security",
        "tenant.resolve",
        "tenant_mismatch",
    )
    assert event.tenant_id is None and event.actor_kind == "anonymous"


@pytest.mark.django_db
def test_history_older_than_the_retention_period_is_purged(world: World) -> None:
    audit = {"HASH_CHAIN": True, "RETENTION": "365d"}
    with override_settings(SANDCORP_KIT={**settings.SANDCORP_KIT, "AUDIT": audit}):
        newest = AuditEvent.objects.latest("at").at
        with use_clock(FixedClock(newest + timedelta(days=366))):
            call_command("kit_audit_purge", stdout=StringIO())
        assert _timeline(world.manager, world.booking) == []

        response = _patch(world.teacher, world.booking, {"memo": "창가 자리"}, "req-after")
        assert response.status_code == 200  # type: ignore[attr-defined]
        items = _timeline(world.manager, world.booking)
        assert [i["action"] for i in items] == ["booking.updated"]
        call_command("kit_audit_verify", stdout=StringIO())


@pytest.mark.django_db
def test_timeline_stays_inside_tenant(world: World) -> None:
    assert _timeline(world.outsider, world.booking, tenant="byeol") == []
    assert world.manager.get("/kit/audit/nothing/1/", headers=HANBIT).status_code == 404
    assert (
        Client().get(f"/kit/audit/booking/{world.booking.pk}/", headers=HANBIT).status_code == 401
    )
