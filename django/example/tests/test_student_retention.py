"""데모 시나리오 — 보호자 연락처 암호화·블라인드 인덱스 검색, 수강 종료 3년 뒤 익명화(M13).

입구마다 성공과 거부를 본다: 수강생 상세(마스킹·원문), 수강생 내보내기(인덱스 검색·정렬 거부),
`kit_privacy purge`(파기)·`keys`(키 상태), 다른 학원은 보이지 않는다.
"""

from __future__ import annotations

import io
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any

import pytest
from booking.models import Student
from django.core.management import call_command
from django.db import connection
from django.test import Client
from openpyxl import load_workbook

from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.privacy import ledger_fake
from sandcorp_kit.privacy.models import AccessLog
from tests.people import login, member

HANBIT = {"X-Tenant": "hanbit"}
DASOM = {"X-Tenant": "dasom"}
GUARDIAN = "010-3333-4444"
TODAY = datetime(2030, 6, 1, 3, 0, tzinfo=UTC)


@dataclass
class World:
    hanbit: Tenant
    student: Student
    director: Client
    registrar: Client
    dasom_director: Client


@pytest.fixture
def world(db: None) -> Iterator[World]:
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛")
    dasom = Tenant.objects.create(slug="dasom", name="다솜")
    director = login(member(hanbit, "director", "admin"))
    registrar = login(member(hanbit, "registrar", "registrar"))
    dasom_director = login(member(dasom, "dasom-director", "admin"))
    with with_tenant(hanbit):
        student = Student.objects.create(
            name="김가람",
            phone="010-1111-2222",
            guardian_phone=GUARDIAN,
            ended_on=date(2026, 1, 1),
        )
        Student.objects.create(name="이나래", phone="010-5555-6666", guardian_phone="010-7777-8888")
    with with_tenant(dasom):
        Student.objects.create(name="다솜 학생", phone="010-9999-0000", guardian_phone=GUARDIAN)
    yield World(hanbit, student, director, registrar, dasom_director)


def _export(client: Client, query: str, header: dict[str, str] = HANBIT) -> Any:
    return client.get(f"/api/students/export?reason=확인&{query}", headers=header)


def _names(response: Any) -> list[object]:
    book = load_workbook(io.BytesIO(b"".join(response.streaming_content)))
    sheet = book.active
    assert sheet is not None
    return [row[0] for row in sheet.iter_rows(min_row=2, values_only=True)]


def _stored(pk: int) -> str:
    with connection.cursor() as cursor:
        cursor.execute("SELECT guardian_phone FROM booking_student WHERE id = %s", [pk])
        return str(cursor.fetchone()[0])


def test_guardian_phone_is_sealed_at_rest(world: World) -> None:
    assert _stored(world.student.pk).startswith("enc1:") and GUARDIAN not in _stored(
        world.student.pk
    )


def test_detail_masks_the_guardian_phone_and_reveal_is_logged(world: World) -> None:
    url = f"/api/students/{world.student.pk}"
    masked = world.director.get(url, headers=HANBIT).json()
    assert masked["guardian_phone"] == "010-****-4444"
    assert GUARDIAN not in repr(masked)
    denied = world.registrar.get(f"{url}?reveal=guardian_phone&reason=확인", headers=HANBIT)
    assert (denied.status_code, denied.json()["error"]) == (403, "insufficient_scope")
    shown = world.director.get(f"{url}?reveal=guardian_phone&reason=상담", headers=HANBIT).json()
    assert shown["guardian_phone"] == GUARDIAN
    with with_tenant(world.hanbit):
        row = AccessLog.objects.get(action="reveal")
        assert row.reason == "상담" and GUARDIAN not in str(row.detail)


def test_export_finds_by_exact_guardian_phone_through_the_blind_index(world: World) -> None:
    found = _export(world.director, "filter[guardian_phone]=01033334444")
    assert (found.status_code, _names(found)) == (200, ["김*람"])
    other = _export(world.director, "filter[guardian_phone]=010-0000-0000")
    assert (other.status_code, _names(other)) == (200, [])


def test_other_tenant_does_not_see_the_same_guardian_phone(world: World) -> None:
    found = _export(world.dasom_director, f"filter[guardian_phone]={GUARDIAN}", DASOM)
    names = _names(found)
    assert found.status_code == 200 and len(names) == 1 and "김" not in repr(names)


def test_sealed_column_refuses_sort_and_partial_filters(world: World) -> None:
    for query in ("sort=guardian_phone", "filter[guardian_phone__in]=1,2", "sort=-guardian_phone"):
        response = _export(world.director, query)
        assert (response.status_code, response.json()["error"]) == (400, "invalid_filter")


def test_purge_command_anonymizes_students_past_the_retention(world: World) -> None:
    out = io.StringIO()
    with use_clock(FixedClock(TODAY)):
        call_command("kit_privacy", "purge", "--tenant", "hanbit", stdout=out)
    assert "booking.student_ended 파기 1" in out.getvalue()
    shown = world.director.get(f"/api/students/{world.student.pk}", headers=HANBIT).json()
    assert shown["name"] == "탈***원"
    assert "guardian_phone" not in shown
    assert _stored(world.student.pk) == ""
    assert not _names(_export(world.director, f"filter[guardian_phone]={GUARDIAN}"))
    assert [e.pk for e in ledger_fake.LINES] == [str(world.student.pk)]
    assert GUARDIAN not in "".join(e.dumps() for e in ledger_fake.LINES)


def test_keys_command_reports_without_secrets(world: World) -> None:
    out = io.StringIO()
    call_command("kit_privacy", "keys", stdout=out)
    shown = out.getvalue()
    assert "쓰기 키 dev" in shown and "dev: 3건" in shown
    assert GUARDIAN not in shown
