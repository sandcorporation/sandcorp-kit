"""데모 시나리오 — 관리자 UI 목록·상세(K22)가 부르는 길을 브라우저처럼 따라간다.

`demo_seed` → CSRF 쿠키 → 로그인 → 목록(검색·칩·정렬) → 내보내기 → 상세 → 고치기 → 이력.
화면은 서버가 준 키만 그리므로, 연락처 규칙은 화면이 부르는 입구마다 서버에서 확인한다.
"""

from typing import TYPE_CHECKING

import pytest
from django.core.management import call_command
from django.http import FileResponse, StreamingHttpResponse
from django.test import Client

from tests.shared_rows import shared_fixture

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse as Response

pytestmark = pytest.mark.django_db

HANBIT = {"X-Tenant": "hanbit"}
PHONE = "student__phone"


def browser(username: str) -> Client:
    client = Client(enforce_csrf_checks=True)
    client.get("/kit/auth/csrf/")
    response = client.post(
        "/kit/auth/login/",
        {"username": username, "password": "pw-for-test"},
        content_type="application/json",
        headers={"X-CSRFToken": client.cookies["csrftoken"].value},
    )
    assert response.status_code == 200
    return client


def write(client: Client, method: str, path: str, body: object) -> "Response":
    headers = {**HANBIT, "X-CSRFToken": client.cookies["csrftoken"].value}
    send = client.patch if method == "patch" else client.post
    return send(path, body, content_type="application/json", headers=headers)


def _text(response: "Response") -> str:
    if isinstance(response, StreamingHttpResponse | FileResponse):
        return b"".join(response.streaming_content).decode("utf-8-sig")
    return response.content.decode("utf-8-sig")


def _seed() -> bool:
    """데모 씨앗을 모듈에서 한 번 심는다(`shared_rows.py`)."""
    call_command("demo_seed", password="pw-for-test")
    return True


seeded = shared_fixture(_seed, name="seeded")


def _own_booking(client: Client) -> dict[str, str | int]:
    items = client.get(
        "/api/bookings", {"filter[status]": "requested", "sort": "student__name"}, headers=HANBIT
    ).json()["items"]
    return next(i for i in items if i["course__name"] == "수학 1반")


def test_director_list_with_chips_sort_and_export(seeded: None) -> None:
    director = browser("director")
    page = director.get(
        "/api/bookings",
        {"filter[status__in]": "requested,confirmed", "sort": "-starts_at", "page_size": "50"},
        headers=HANBIT,
    ).json()
    assert page["total"] == 5
    assert all(PHONE in item for item in page["items"])
    starts = [i["starts_at"] for i in page["items"]]
    assert starts == sorted(starts, reverse=True)
    found = director.get("/api/bookings", {"q": "0105"}, headers=HANBIT).json()
    assert [i["student__name"] for i in found["items"]] == ["가*****정"]

    export = director.get(
        "/api/bookings/export",
        {
            "filter[status__in]": "requested,confirmed",
            "format": "csv",
            "reveal": "1",
            "reason": "월말 정산",
        },
        headers=HANBIT,
    )
    assert export.status_code == 200
    body = _text(export)
    assert "010-0000-0101" in body


def test_teacher_never_receives_contacts_on_any_screen_entrance(seeded: None) -> None:
    """연락처 규칙의 입구: 목록·검색·상세·고치기 응답·수업 바꾸기 응답·내보내기."""
    teacher = browser("teacher")
    page = teacher.get("/api/bookings", headers=HANBIT).json()
    assert page["items"] and all(PHONE not in i for i in page["items"])
    assert teacher.get("/api/bookings", {"q": "0101"}, headers=HANBIT).json()["total"] == 0

    own = _own_booking(teacher)
    detail = teacher.get(f"/api/bookings/{own['id']}", headers=HANBIT)
    assert detail.status_code == 200 and PHONE not in detail.json()

    patched = write(teacher, "patch", f"/api/bookings/{own['id']}", {"memo": "창가 자리"})
    assert patched.status_code == 200
    assert PHONE not in patched.json()

    moved = write(
        teacher, "post", f"/api/bookings/{own['id']}/course", {"course_id": own["course"]}
    )
    assert moved.status_code == 200
    assert PHONE not in moved.json()

    export = teacher.get("/api/bookings/export", {"format": "csv"}, headers=HANBIT)
    body = _text(export)
    assert "010-0000-" not in body


def test_detail_edit_then_timeline(seeded: None) -> None:
    teacher = browser("teacher")
    own = _own_booking(teacher)
    assert (
        write(teacher, "patch", f"/api/bookings/{own['id']}", {"memo": "창가 자리"}).status_code
        == 200
    )
    timeline = teacher.get(f"/kit/audit/booking/{own['id']}/", headers=HANBIT).json()["items"]
    assert timeline[-1]["changes"] == {"memo": ["", "창가 자리"]}
    assert timeline[-1]["actor"]["display"] == "teacher"


def test_detail_edit_errors_come_back_in_the_form_shape(seeded: None) -> None:
    teacher = browser("teacher")
    own = _own_booking(teacher)
    url = f"/api/bookings/{own['id']}"
    denied = write(teacher, "patch", url, {"status": "confirmed", "memo": "x"})
    assert denied.status_code == 403
    assert denied.json()["error"] == "insufficient_scope"
    bad = write(teacher, "patch", url, {"status": "nope", "memo": "y" * 201})
    assert bad.status_code == 400
    assert bad.json()["fields"] == {"status": ["invalid_choice"], "memo": ["invalid"]}
    assert teacher.get(url, headers=HANBIT).json()["memo"] == ""


def test_writes_need_csrf_and_scope(seeded: None) -> None:
    viewer = browser("viewer")
    own = _own_booking(viewer)
    url = f"/api/bookings/{own['id']}"
    no_csrf = viewer.patch(url, {"memo": "x"}, content_type="application/json", headers=HANBIT)
    assert no_csrf.status_code == 403
    assert write(viewer, "patch", url, {"memo": "x"}).status_code == 403
    assert viewer.get(f"/kit/audit/booking/{own['id']}/", headers=HANBIT).status_code == 403


def test_history_masks_the_student_name_like_the_list_head(seeded: None) -> None:
    teacher = browser("teacher")
    own = _own_booking(teacher)
    head = teacher.get(f"/api/bookings/{own['id']}", headers=HANBIT).json()["student__name"]
    timeline = teacher.get(f"/kit/audit/booking/{own['id']}/", headers=HANBIT).json()["items"]
    created = next(i for i in timeline if "student" in i["shown"])
    assert head.startswith("가") and "*" in head
    assert created["shown"]["student"] == [None, head]  # 이력의 학생 칸도 같은 글자


def test_students_list_searches_and_masks_and_needs_the_read_scope(seeded: None) -> None:
    director = browser("director")
    page = director.get("/api/students", {"sort": "name"}, headers=HANBIT).json()
    assert page["total"] == 7
    first = page["items"][0]
    assert first["name"] == "가*****강" and first["phone"] == "010-****-0106"
    assert first["course__name"] == "심화 수학"
    found = director.get("/api/students", {"q": "0105"}, headers=HANBIT).json()
    assert [i["name"] for i in found["items"]] == ["가*****정"]
    detail = director.get(f"/api/students/{first['id']}", headers=HANBIT)
    assert detail.status_code == 200 and detail.json()["name"] == "가*****강"
    # 읽는 스코프가 없는 역할(강사·열람자)은 목록을 받지 못한다.
    assert browser("teacher").get("/api/students", headers=HANBIT).status_code == 403
    assert browser("viewer").get("/api/students", headers=HANBIT).status_code == 403


def test_seeded_summary_masks_student_names_like_the_list_head(seeded: None) -> None:
    director = browser("director")
    head = director.get("/api/students", {"q": "0105"}, headers=HANBIT).json()["items"][0]["name"]
    runs = director.get("/kit/ai/runs?purpose=summary.daily", headers=HANBIT).json()["data"]
    text = runs[0]["output"]["text"]
    assert f"첫 취소({head})" in text  # 요약 글의 이름도 목록 머리와 같은 글자
    assert "가상 학생" not in text
