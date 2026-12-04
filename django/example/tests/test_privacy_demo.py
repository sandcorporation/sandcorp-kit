"""데모 시나리오 — 개인정보 노출 통제(M13): 마스킹·원문 열람·내보내기 사유·접속기록·가져오기.

입구마다 성공과 거부를 본다: 수강생 상세(`?reveal=`), 예약 목록·MCP(마스킹), 수강생 내보내기
(사유·`reveal=1`), 접속기록 조회·점검 HTTP, 가져오기(마스킹 값 되올림), 감사·로그·AI 입력.
"""

from __future__ import annotations

import io
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

import pytest
from booking.models import Booking, Course, Student
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from openpyxl import Workbook, load_workbook

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.core import logs
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.fields import pii_policy
from sandcorp_kit.core.models import Membership, Tenant
from sandcorp_kit.privacy.models import AccessLog
from tests.people import login, member
from tests.shared_rows import shared_fixture

HANBIT = {"X-Tenant": "hanbit"}
DASOM = {"X-Tenant": "dasom"}
NAME, PHONE, EMAIL = "김가람", "010-1234-5678", "garam@example.com"
MASKED = {"name": "김*람", "phone": "010-****-5678", "email": "ga***@example.com"}


@dataclass
class World:
    hanbit: Tenant
    student: Student
    other_student: Student
    director: Client
    registrar: Client
    teacher: Client
    dasom_director: Client
    anonymous: Client


@dataclass
class Rows:
    """모듈에서 한 번 만드는 DB 행(`shared_rows.py`) — 로그인한 `Client` 는 시험마다 만든다."""

    hanbit: Tenant
    student: Student
    other_student: Student
    director: Membership
    registrar: Membership
    teacher: Membership
    dasom_director: Membership


def _build_world() -> Rows:
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛")
    dasom = Tenant.objects.create(slug="dasom", name="다솜")
    director = member(hanbit, "director", "admin")
    registrar = member(hanbit, "registrar", "registrar")
    teacher = member(hanbit, "teacher", "staff")
    dasom_director = member(dasom, "dasom-director", "admin")
    with with_tenant(hanbit):
        math = Course.objects.create(name="수학 1반")
        student = Student.objects.create(name=NAME, phone=PHONE, email=EMAIL)
        Booking.objects.create(course=math, student=student, status="confirmed")
    with with_tenant(dasom):
        other = Student.objects.create(name="이다솜", phone="010-9999-0000")
    return Rows(hanbit, student, other, director, registrar, teacher, dasom_director)


@contextmanager
def _enter_world(rows: Rows) -> Iterator[World]:
    yield World(
        rows.hanbit,
        rows.student,
        rows.other_student,
        login(rows.director),
        login(rows.registrar),
        login(rows.teacher),
        login(rows.dasom_director),
        Client(),
    )


world = shared_fixture(_build_world, _enter_world, name="world")


def _logs(action: str | None = None) -> list[AccessLog]:
    found = AccessLog.objects.order_by("chain_seq")
    return list(found.filter(action=action) if action else found)


def _detail(
    client: Client, student: Student, query: str = "", header: dict[str, str] = HANBIT
) -> Any:
    return client.get(f"/api/students/{student.pk}{query}", headers=header)


# --- 수강생 상세: 마스킹 · 원문 열람 ---------------------------------------------------------


def test_detail_is_masked_by_default(world: World) -> None:
    for client in (world.director, world.registrar):
        shown = _detail(client, world.student).json()
        assert {k: shown[k] for k in MASKED} == MASKED
    with with_tenant(world.hanbit):
        assert AccessLog.objects.filter(action="reveal").count() == 0


def test_reveal_returns_raw_and_leaves_access_log_audit_and_event(world: World) -> None:
    response = _detail(world.director, world.student, "?reveal=name,phone&reason=상담 연락")
    assert response.status_code == 200
    assert response.json() == {"id": world.student.pk, "name": NAME, "phone": PHONE}
    with with_tenant(world.hanbit):
        (row,) = _logs("reveal")
        assert (row.target_type, row.target_id, row.reason) == (
            "booking.Student",
            str(world.student.pk),
            "상담 연락",
        )
        assert row.detail == {"fields": ["name", "phone"]}
        assert row.actor_display or row.user_id
        revealed = AuditEvent.objects.filter(action="privacy.revealed")
        assert revealed.count() == 1
        raw = f"{revealed[0].meta} {row.detail} {row.reason} {row!r}"
        assert PHONE not in raw and NAME not in raw  # 기록에는 원문이 없다


def test_reveal_without_scope_is_403_and_leaves_no_row(world: World) -> None:
    response = _detail(world.registrar, world.student, "?reveal=phone&reason=확인")
    assert (response.status_code, response.json()["error"]) == (403, "insufficient_scope")
    assert PHONE not in response.content.decode()
    with with_tenant(world.hanbit):
        assert _logs("reveal") == []


def test_reveal_of_non_pii_or_unreadable_or_empty_field_is_400(world: World) -> None:
    for query in ("?reveal=course", "?reveal=access_code_hash", "?reveal=nope"):
        response = _detail(world.director, world.student, query)
        assert response.status_code == 400, query
        assert response.json()["error"] == "invalid_args"


def test_reveal_is_tenant_scoped(world: World) -> None:
    # 다른 학원의 수강생은 남의 학원 요청에서 없는 것과 같다.
    response = _detail(world.dasom_director, world.student, "?reveal=phone&reason=x", DASOM)
    assert response.status_code == 404
    own = _detail(world.dasom_director, world.other_student, "?reveal=phone&reason=x", DASOM)
    assert own.status_code == 200
    with with_tenant(world.hanbit):
        assert _logs("reveal") == []


def test_detail_denials(world: World) -> None:
    assert _detail(world.teacher, world.student).status_code == 403  # student.update 없음
    assert _detail(world.anonymous, world.student).status_code in (401, 403)
    assert _detail(world.director, world.student).status_code == 200


# --- 목록·MCP·예약 상세: 마스킹 + 조회 기록 ---------------------------------------------------


def test_booking_list_and_detail_are_masked_and_logged(world: World) -> None:
    listed = world.director.get("/api/bookings", headers=HANBIT).json()
    assert listed["items"][0]["student__name"] == MASKED["name"]
    assert listed["items"][0]["student__phone"] == MASKED["phone"]
    with with_tenant(world.hanbit):
        booking_id = Booking.objects.get(student=world.student).pk
    detail = world.director.get(f"/api/bookings/{booking_id}", headers=HANBIT)
    assert detail.status_code == 200
    assert detail.json()["student__phone"] == MASKED["phone"]
    with with_tenant(world.hanbit):
        views = _logs("view")
        assert views and views[0].target_type == "booking.Booking"
        assert views[0].count >= 1
        assert PHONE not in str(views[0].detail)


# --- 수강생 내보내기: 사유 · 마스킹 · 원문 ----------------------------------------------------


def _export(client: Client, query: str) -> Any:
    return client.get(f"/api/students/export?{query}", headers=HANBIT)


def _cells(response: Any) -> list[tuple[object, ...]]:
    book = load_workbook(io.BytesIO(b"".join(response.streaming_content)))
    sheet = book.active
    assert sheet is not None
    return list(sheet.iter_rows(values_only=True))


def test_export_needs_a_reason_and_leaves_nothing_without_it(world: World) -> None:
    response = _export(world.director, "")
    assert (response.status_code, response.json()["fields"]) == (400, {"reason": ["required"]})
    with with_tenant(world.hanbit):
        assert _logs("export") == []


def test_export_is_masked_with_a_reason_and_logged(world: World) -> None:
    response = _export(world.registrar, "reason=명단 확인")
    assert response.status_code == 200
    rows = _cells(response)
    body = repr(rows)
    assert PHONE not in body and NAME not in body and EMAIL not in body
    assert MASKED["phone"] in body and MASKED["name"] in body
    with with_tenant(world.hanbit):
        (row,) = _logs("export")
        assert row.reason == "명단 확인" and row.count == 1
        assert row.detail["reveal"] is False


def test_export_reveal_needs_scope_and_reason(world: World) -> None:
    denied = _export(world.registrar, "reveal=1&reason=원문")
    assert (denied.status_code, denied.json()["error"]) == (403, "insufficient_scope")
    no_reason = _export(world.director, "reveal=1")
    assert no_reason.status_code == 400
    granted = _export(world.director, "reveal=1&reason=백업")
    assert granted.status_code == 200
    body = repr(_cells(granted))
    assert PHONE in body and NAME in body
    with with_tenant(world.hanbit):
        (row,) = _logs("export")  # 거부된 시도는 기록 없이 막혔다
        assert row.detail["reveal"] is True and row.reason == "백업"


def test_masked_export_cannot_be_uploaded_over_real_data(world: World) -> None:
    masked = b"".join(_export(world.director, "reason=내려받기").streaming_content)
    uploaded = world.director.post(
        "/kit/sheets/specs/students/imports",
        {"file": SimpleUploadedFile("students.xlsx", masked)},
        headers=HANBIT,
    ).json()
    assert uploaded["valid"] == 0 and uploaded["invalid"] >= 1
    codes = {e["code"] for e in uploaded["errors"]}
    assert "masked_value" in codes
    assert PHONE not in repr(uploaded) and NAME not in repr(uploaded)
    with with_tenant(world.hanbit):
        assert Student.objects.get(pk=world.student.pk).phone.endswith("5678")
        assert Student.objects.get(pk=world.student.pk).name == NAME


def test_import_errors_and_error_file_never_hold_raw_pii(world: World) -> None:
    book = Workbook()
    sheet = book.active
    assert sheet is not None
    sheet.append(["이름", "연락처", "이메일", "수업"])
    sheet.append(["박하늘", "010-5555-6666", "not-mail", None])
    out = io.BytesIO()
    book.save(out)
    job = world.director.post(
        "/kit/sheets/specs/students/imports",
        {"file": SimpleUploadedFile("students.xlsx", out.getvalue())},
        headers=HANBIT,
    ).json()
    assert "not-mail" not in repr(job["errors"])
    url = f"/kit/sheets/imports/{job['id']}/errors.xlsx"
    response = world.director.get(url, headers=HANBIT)
    assert response.status_code == 200
    book2 = load_workbook(io.BytesIO(response.content))
    cells = repr(list(book2.active.iter_rows(values_only=True)))  # type: ignore[union-attr]
    assert "010-5555-6666" not in cells and "박하늘" not in cells
    with with_tenant(world.hanbit):
        assert _logs("download")  # 오류 파일 내려받기도 접속기록


# --- 접속기록 조회·점검 HTTP ------------------------------------------------------------------


def test_access_log_http_success_denial_and_isolation(world: World) -> None:
    _detail(world.director, world.student, "?reveal=phone&reason=확인")
    ok = world.director.get("/kit/privacy/access-log", headers=HANBIT)
    assert ok.status_code == 200
    items = ok.json()["items"]
    assert [i["action"] for i in items] == ["reveal"]
    assert PHONE not in ok.content.decode() and NAME not in ok.content.decode()
    assert world.registrar.get("/kit/privacy/access-log", headers=HANBIT).status_code == 403
    assert world.teacher.get("/kit/privacy/access-log", headers=HANBIT).status_code == 403
    assert world.anonymous.get("/kit/privacy/access-log", headers=HANBIT).status_code in (401, 403)
    other = world.dasom_director.get("/kit/privacy/access-log", headers=DASOM).json()
    assert other["items"] == []  # 남의 학원 기록은 보이지 않는다
    filtered = world.director.get("/kit/privacy/access-log?action=export", headers=HANBIT).json()
    assert filtered["items"] == []


@pytest.mark.parametrize("query", ["action=nope", "page=0", "page=x", "since=bad", "x=1"])
def test_access_log_http_bad_query_is_400(world: World, query: str) -> None:
    response = world.director.get(f"/kit/privacy/access-log?{query}", headers=HANBIT)
    assert (response.status_code, response.json()["error"]) == (400, "invalid_filter")


def test_access_review_http(world: World) -> None:
    _cells(
        _export(world.director, "reveal=1&reason=백업")
    )  # 끝까지 읽는다 — 닫기만 하면 PG 연결이 닫힌다
    ok = world.director.get("/kit/privacy/access-review", headers=HANBIT)
    assert ok.status_code == 200
    body = ok.json()
    assert body["chain_ok"] is True and body["total"] == 1
    assert world.registrar.get("/kit/privacy/access-review", headers=HANBIT).status_code == 403
    assert (
        world.director.get("/kit/privacy/access-review?since=bad", headers=HANBIT).status_code
        == 400
    )


# --- 감사 · 로그 · AI 입력 · repr ------------------------------------------------------------


def test_audit_rows_hold_masked_values_only(world: World) -> None:
    with with_tenant(world.hanbit):
        student = Student.objects.get(pk=world.student.pk)
        student.phone = "010-7777-8888"
        student.save()
        rows = repr(list(AuditEvent.objects.values_list("meta", "changes")))
    assert "010-1234-5678" not in rows and "010-7777-8888" not in rows
    assert "010-****-8888" in rows


def test_log_redaction_and_ai_input_are_masked(world: World) -> None:
    shown = logs.redact({"phone": PHONE, "email": EMAIL, "name": NAME, "memo": "그대로"})
    assert shown == {
        "phone": MASKED["phone"],
        "email": MASKED["email"],
        "name": MASKED["name"],
        "memo": "그대로",
    }
    assert PHONE not in repr(shown) and NAME not in repr(shown)
    policy = pii_policy()
    assert policy is not None
    scrubbed = policy.scrub_input(
        {"phone": PHONE, "note": f"{NAME} 연락처 010-9999-1111, 메일 {EMAIL}, 900101-1234567"}
    )
    text = repr(scrubbed)
    for raw in (PHONE, "010-9999-1111", EMAIL, "900101-1234567"):
        assert raw not in text, raw


def test_access_log_reprs_leave_no_pii(world: World) -> None:
    _detail(world.director, world.student, "?reveal=phone&reason=확인")
    with with_tenant(world.hanbit):
        (log,) = _logs("reveal")
        assert PHONE not in repr(log) and PHONE not in str(log) and "확인" not in repr(log)
