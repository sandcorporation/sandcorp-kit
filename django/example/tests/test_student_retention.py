"""데모 시나리오 — 보호자 연락처 암호화·블라인드 인덱스 검색, 수강 종료 3년 뒤 익명화(M13).

입구마다 성공과 거부를 본다: 수강생 상세(마스킹·원문), 수강생 내보내기(인덱스 검색·정렬 거부),
`kit_privacy purge`(파기)·`keys`(키 상태), 다른 학원은 보이지 않는다.
"""

from __future__ import annotations

import io
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any

from booking.models import Student
from django.core.management import call_command
from django.db import connection
from django.test import Client
from openpyxl import load_workbook

from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Membership, Tenant
from sandcorp_kit.privacy import ledger_fake
from sandcorp_kit.privacy.models import AccessLog
from tests.people import login, member
from tests.shared_rows import shared_fixture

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


@dataclass
class Rows:
    """모듈에서 한 번 만드는 DB 행(`shared_rows.py`) — 로그인한 `Client` 는 시험마다 만든다."""

    hanbit: Tenant
    student: Student
    director: Membership
    registrar: Membership
    dasom_director: Membership


def _build_world() -> Rows:
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛")
    dasom = Tenant.objects.create(slug="dasom", name="다솜")
    director = member(hanbit, "director", "admin")
    registrar = member(hanbit, "registrar", "registrar")
    dasom_director = member(dasom, "dasom-director", "admin")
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
    return Rows(hanbit, student, director, registrar, dasom_director)


@contextmanager
def _enter_world(rows: Rows) -> Iterator[World]:
    yield World(
        rows.hanbit,
        rows.student,
        login(rows.director),
        login(rows.registrar),
        login(rows.dasom_director),
    )


world = shared_fixture(_build_world, _enter_world, name="world")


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


def test_masked_detail_records_access(world: World) -> None:
    """마스킹한 상세도 개인정보 열람이다 — 목록과 같은 조회 접속기록 한 줄."""
    from booking.models import Booking, Course

    with with_tenant(world.hanbit):
        course = Course.objects.create(name="수학 1반")
        booking = Booking.objects.create(course=course, student=world.student, status="confirmed")
        assert not AccessLog.objects.exists()
    response = world.registrar.get(f"/api/students/{world.student.pk}", headers=HANBIT)
    assert response.status_code == 200
    with with_tenant(world.hanbit):
        row = AccessLog.objects.get(action="view")
        assert (row.target_type, row.count) == ("booking.Student", 1)
        assert row.detail["fields"] and GUARDIAN not in str(row.detail)
    response = world.registrar.get(f"/api/bookings/{booking.pk}", headers=HANBIT)
    assert response.status_code == 200
    with with_tenant(world.hanbit):
        assert AccessLog.objects.filter(action="view", target_type="booking.Booking").count() == 1


def test_messages_are_purged_with_student(world: World) -> None:
    """수강생 파기는 딸린 알림·AI 기록·제안·문의·견적서까지 같이 — 이름이 남지 않는다."""
    from booking import inquiries, services
    from booking.models import Booking, Course, Inquiry
    from booking.notify import INQUIRY_REPLY, install_templates
    from booking.retention import POLICY
    from django.db.models import Q

    from sandcorp_kit.ai.models import AiRun, Proposal
    from sandcorp_kit.core.clock import now
    from sandcorp_kit.documents.models import Document
    from sandcorp_kit.notify import service as notify
    from sandcorp_kit.notify.models import Message
    from sandcorp_kit.privacy import retention

    with with_tenant(world.hanbit), use_clock(FixedClock(TODAY)):
        install_templates()
        Student.objects.filter(pk=world.student.pk).update(email="garam@example.com")
        student = Student.objects.get(pk=world.student.pk)
        course = Course.objects.create(name="수학 1반")
        booking = Booking.objects.create(course=course, student=student, status="confirmed")
        inquiry = Inquiry.objects.create(student=student, subject="환불 문의", body="김가람 입니다")
        services.notify_confirmed(booking)
        notify.send(
            INQUIRY_REPLY,
            to=student.email,
            vars={"student": student.name, "subject": inquiry.subject, "body": "김가람님 답장"},
            related=inquiry,
        )
        proposal = Proposal.objects.create(
            action_key="inquiry.reply",
            target_type="booking.inquiry",
            target_id=str(inquiry.pk),
            payload={"inquiry": inquiry.pk, "body": "김가람님 답장"},
            draft_text="김가람님 답장",
            reason="문의 「환불 문의」에 대한 답장 초안",
            origin="manual",
            expires_at=now(),
        )
        run = AiRun.objects.create(
            purpose=inquiries.PURPOSE,
            provider="fake",
            model="fake",
            input_ref=f"inquiry:{inquiry.pk}",
            input_digest="0" * 64,
            input_text="김가람 환불 문의",
            output={"text": "김가람님"},
            month="2030-06",
            principal="u1",
            principal_kind="user",
        )
        quote = Document.objects.create(
            type="quote",
            key=f"quote:{booking.pk}",
            ref=f"booking:{booking.pk}",
            year=2030,
            seq=1,
            number="Q-1",
            template_version=1,
            data={"customer": "김가람"},
            created_by="u1",
            created_at=now(),
        )
        assert retention.run_policy(POLICY, TODAY) == 1
        blob = " ".join(
            str(value)
            for rows in (
                Message.objects.values_list("body", "vars", "subject", "recipient"),
                Inquiry.objects.values_list("subject", "body", "reply"),
                Proposal.objects.filter(pk=proposal.pk).values_list(
                    "payload", "draft_text", "reason"
                ),
                AiRun.objects.filter(pk=run.pk).values_list("input_text", "output"),
                Document.objects.filter(pk=quote.pk).values_list("data"),
            )
            for value in rows
        )
        assert Message.objects.count() == 2 and "김가람" not in blob
        assert "garam@example.com" not in blob
        assert Message.objects.filter(~Q(body="파기됨")).count() == 0
