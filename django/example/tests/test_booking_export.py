"""데모 시나리오 — 예약 목록 내보내기(xlsx·CSV)와 양식.

목록 필터·검색·정렬이 그대로 적용되고, 연락처는 `student.read_contact` 가 있는 원장에게만 열로
나온다. 사용자가 넣은 `=…`·`@…`·`+…` 메모는 엑셀에서 문자열 칸, CSV 에서 `'` 접두.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from io import BytesIO

import pytest
from booking.models import Booking, Course, Student
from django.http import FileResponse, StreamingHttpResponse
from django.test import Client
from openpyxl import load_workbook

from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Membership, Tenant
from sandcorp_kit.sheets import export
from tests.people import login, member
from tests.shared_rows import shared_fixture

HANBIT = {"X-Tenant": "hanbit"}
URL = "/api/bookings/export"


@dataclass
class World:
    director: Client
    instructor: Client


@dataclass
class Rows:
    """모듈에서 한 번 만드는 DB 행(`shared_rows.py`) — 로그인한 `Client` 는 시험마다 만든다."""

    director: Membership
    instructor: Membership


def _build_world() -> Rows:
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛")
    other = Tenant.objects.create(slug="dasom", name="다솜")
    director = member(hanbit, "director", "admin")
    instructor = member(hanbit, "teacher", "staff")
    with with_tenant(hanbit):
        math = Course.objects.create(name="수학 1반")
        kim = Student.objects.create(name="가상 학생 김", phone="01000001234")
        lee = Student.objects.create(name="가상 학생 이", phone="0212345678")
        Booking.objects.create(
            course=math,
            student=kim,
            status="confirmed",
            memo="=1+1",
            starts_at=datetime(2026, 3, 5, 9, 0, tzinfo=UTC),
        )
        Booking.objects.create(course=math, student=lee, memo="@SUM(A1)")
        Booking.objects.create(course=math, student=kim, status="cancelled", memo="+cmd")
    with with_tenant(other):
        Booking.objects.create(
            course=Course.objects.create(name="다른 학원 수업"),
            student=Student.objects.create(name="가상 학생 박", phone="01000009999"),
        )
    return Rows(director, instructor)


@contextmanager
def _enter_world(rows: Rows) -> Iterator[World]:
    yield World(login(rows.director), login(rows.instructor))


world = shared_fixture(_build_world, _enter_world, name="world")


def _body(response: object) -> bytes:
    assert isinstance(response, FileResponse | StreamingHttpResponse)
    return b"".join(response.streaming_content)  # type: ignore[arg-type]


REASON = "reason=%EC%9B%94%EB%A7%90+%EC%A0%95%EC%82%B0"  # 월말 정산


def _sheet(client: Client, query: str = "", *, reveal: bool = False) -> list[list[object]]:
    """개인정보 열이 든 내보내기는 사유가 필요하고, 원문은 `reveal=1`(+ `privacy.reveal`)로만."""
    extra = f"&{REASON}" + ("&reveal=1" if reveal else "")
    response = client.get(f"{URL}?{query}{extra}", headers=HANBIT)
    assert response.status_code == 200, response.content
    assert response["Content-Disposition"] == 'attachment; filename="bookings.xlsx"'
    book = load_workbook(BytesIO(_body(response)))
    sheet = book["예약"]
    for row in sheet.iter_rows(min_row=2):
        for cell in row:
            if isinstance(cell.value, str):
                assert cell.data_type == "s"  # 수식 칸이 없다
    return [list(r) for r in sheet.iter_rows(values_only=True)]


def test_director_exports_filtered_list_as_xlsx(world: World) -> None:
    rows = _sheet(
        world.director, "filter[status__in]=confirmed,requested&sort=student__name", reveal=True
    )
    assert rows[0] == ["번호", "상태", "수업 시작", "수업", "학생", "연락처", "메모"]
    assert [r[1:] for r in rows[1:]] == [
        ["확정", datetime(2026, 3, 5, 18, 0), "수학 1반", "가상 학생 김", "010-0000-1234", "=1+1"],
        ["신청", None, "수학 1반", "가상 학생 이", "02-1234-5678", "@SUM(A1)"],
    ]


def test_phone_column_is_formatted_and_old_values_stay_as_typed(world: World) -> None:
    """연락처 칸 내보내기(M0.2 ⑥) — 읽히는 번호는 `formatted()`, 옛 값은 원문 그대로."""
    hanbit = Tenant.objects.get(slug="hanbit")
    with with_tenant(hanbit):
        Student.objects.filter(name="가상 학생 김").update(phone="+821000001234")
        Student.objects.filter(name="가상 학생 이").update(phone="옛 값 0000")
    rows = _sheet(
        world.director, "filter[status__in]=confirmed,requested&sort=student__name", reveal=True
    )
    assert [r[5] for r in rows[1:]] == ["010-0000-1234", "옛 값 0000"]


def test_instructor_gets_no_contact_column(world: World) -> None:
    rows = _sheet(world.instructor, "q=김")
    assert rows[0] == ["번호", "상태", "수업 시작", "수업", "학생", "메모"]
    assert sorted(str(r[5]) for r in rows[1:]) == ["+cmd", "=1+1"]
    response = world.instructor.get(f"{URL}?filter[student__phone]=01000001234", headers=HANBIT)
    assert response.status_code == 400  # 못 읽는 필드로 거르기


def test_csv_prefixes_formula_like_values(world: World) -> None:
    response = world.director.get(
        f"{URL}?format=csv&sort=-status&{REASON}&reveal=1", headers=HANBIT
    )
    assert response["Content-Type"] == "text/csv; charset=utf-8"
    body = _body(response)
    assert body.startswith(b"\xef\xbb\xbf")
    lines = body.decode("utf-8-sig").splitlines()
    assert lines[0] == "번호,상태,수업 시작,수업,학생,연락처,메모"
    assert [line.split(",", 1)[1] for line in lines[1:]] == [
        "신청,,수학 1반,가상 학생 이,02-1234-5678,'@SUM(A1)",
        "확정,2026-03-05 18:00,수학 1반,가상 학생 김,010-0000-1234,'=1+1",
        "취소,,수학 1반,가상 학생 김,010-0000-1234,'+cmd",
    ]


def test_csv_cp949(world: World) -> None:
    response = world.director.get(f"{URL}?format=csv&encoding=cp949&{REASON}", headers=HANBIT)
    assert response["Content-Type"] == "text/csv; charset=cp949"
    assert _body(response).decode("cp949").startswith("번호,상태")


@pytest.mark.parametrize(
    "query", ["page=2", "group_by=status", "format=pdf", "encoding=euc-jp", "filter[nope]=1"]
)
def test_bad_query_is_rejected(world: World, query: str) -> None:
    response = world.director.get(f"{URL}?{query}", headers=HANBIT)
    assert response.status_code == 400
    assert response.json()["error"] == "invalid_filter"


def test_huge_export_needs_storage(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(export, "EXPORT_MAX_ROWS", 2)
    response = world.director.get(f"{URL}?{REASON}", headers=HANBIT)
    assert response.status_code == 501
    assert response.json()["module"] == "storage"


def test_template_has_example_row_and_dropdown(world: World) -> None:
    response = world.instructor.get("/api/bookings/template.xlsx", headers=HANBIT)
    assert response.status_code == 200
    sheet = load_workbook(BytesIO(_body(response)))["예약"]
    rows = [list(r) for r in sheet.iter_rows(values_only=True)]
    assert rows[0][:2] == ["번호", "상태"] and rows[1][1] == "신청"
    (rule,) = sheet.data_validations.dataValidation
    assert (rule.formula1, str(rule.sqref)) == ('"신청,확정,취소,만료"', "B2:B1048576")


def test_export_needs_read_scope(world: World) -> None:
    hanbit = Tenant.objects.get(slug="hanbit")
    outsider = login(member(hanbit, "nobody"))
    assert outsider.get(URL, headers=HANBIT).status_code == 403
