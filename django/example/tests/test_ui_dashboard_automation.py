"""데모 시나리오 — 관리자 UI 대시보드·자동화·가져오기(K23)가 부르는 길을 브라우저처럼 따라간다.

`demo_seed`(규칙 넷 설치 → 예약 → 분류 자동 실행 → 미납 초안 승인 대기) → 로그인 → 대시보드 JSON →
요약 만들기 → 자연어 검색 → 기간 필터 → 다음 행동 → 자동화(규칙·연결·실행 기록) → 승인.
화면은 서버가 준 칸만 그리므로 역할 규칙은 입구마다 서버에서 확인한다.
"""

from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

import pytest
from booking.demo_ai import DemoFakeProvider
from django.core.management import call_command
from django.test import Client
from tests.test_ui_list_detail import HANBIT, browser, write

from sandcorp_kit.ai.providers import FakeProvider, LlmResponse, Usage
from sandcorp_kit.ai.slots import llm_provider
from sandcorp_kit.core.clock import FixedClock, use_clock
from tests.shared_rows import shared_fixture

if TYPE_CHECKING:
    from collections.abc import Iterator

pytestmark = pytest.mark.django_db

NOW = datetime.fromisoformat("2026-11-28T18:00:00+09:00")


def _seed() -> bool:
    """데모 씨앗을 모듈에서 한 번 심는다(`shared_rows.py`) — 시계는 시험마다 건다."""
    with use_clock(FixedClock(NOW)):
        call_command("demo_seed", password="pw-for-test")
    return True


@contextmanager
def _enter_seeded(_: bool) -> "Iterator[None]":
    with use_clock(FixedClock(NOW)):
        yield


seeded = shared_fixture(_seed, _enter_seeded, name="seeded")


def test_seed_installs_rules_with_auto_runs_and_pending_drafts(seeded: None) -> None:
    owner = browser("owner")
    rules = owner.get("/kit/ai/rules", headers=HANBIT).json()["data"]
    # 이름순은 DB 정렬 규칙(collation)을 따른다 — PostgreSQL 의 한글 순서는 코드포인트와 다르다.
    names = {"신규 예약 분류", "미납 독촉 초안", "결석 연락 초안", "일일 요약"}
    assert {r["name"] for r in rules} == names
    by = {r["name"]: r for r in rules}
    assert by["신규 예약 분류"]["auto_7d"] >= 1
    assert by["미납 독촉 초안"]["pending"] == 3  # 신청 상태 예약 셋
    pending = owner.get("/kit/ai/proposals", {"filter[status]": "pending"}, headers=HANBIT).json()[
        "data"
    ]
    assert len(pending) == 3 and all(p["ai_draft"] for p in pending)


def test_dashboard_fields_follow_scopes(seeded: None) -> None:
    director = browser("director").get("/api/dashboard", headers=HANBIT).json()
    assert [s["key"] for s in director["stats"]] == ["month", "requested", "cancelled", "students"]
    assert director["date"] == "2026-11-28"
    assert len(director["trend"]) == 28
    assert sum(p["value"] for p in director["trend"]) == 5  # 11월 신청 3·확정 2(취소·만료 제외)
    assert {t["key"] for t in director["tasks"]} == {"bookings.requested", "ai.pending"}
    # 열람자: 승인 대기·자동화 실패 칸은 싣지 않는다(화면이 가리는 게 아니라 서버가 뺀다).
    viewer = browser("viewer").get("/api/dashboard", headers=HANBIT).json()
    assert {t["key"] for t in viewer["tasks"]} == {"bookings.requested"}
    # 씨앗의 오늘 요약(세 줄)
    assert viewer["summary"]["text"].count("\n") == 2


@pytest.fixture
def demo_ai() -> "Iterator[None]":
    """공개 데모(DEMO_MODE)는 `fake` 이름표가 데모 가짜 AI 다(`booking.apps`) — 시험은 넣어 쓴다."""
    with llm_provider.override({"fake": DemoFakeProvider()}):
        yield


def test_dashboard_summary_round_trip(seeded: None, demo_ai: None) -> None:
    teacher = browser("teacher")
    made = write(teacher, "post", "/api/dashboard/summary", {})
    assert made.status_code == 201
    # 줄이 살아 있다 — 목록 기호가 한 줄에 몰려 찍히지 않는다. 요약 줄의 건수 기준을 글에 둔다.
    lines = made.json()["text"].split("\n")
    assert lines[0] == "2026-11-28 수업 예약 현황"
    assert lines[1].startswith("- 이 날 수업 0건")
    assert lines[2] == "- 날짜 상관없이 확정 대기 3건, 수강생 7명"
    again = teacher.get("/api/dashboard", headers=HANBIT).json()
    assert again["summary"]["ai_run"] == made.json()["ai_run"]


def test_period_filter_on_list(seeded: None) -> None:
    director = browser("director")
    page = director.get(
        "/api/bookings",
        {"filter[starts_at__gte]": "2026-11-04", "filter[starts_at__lte]": "2026-11-05T23:59:59"},
        headers=HANBIT,
    ).json()
    assert {i["starts_at"][:10] for i in page["items"]} == {"2026-11-04", "2026-11-05"}
    bad = director.get("/api/bookings", {"filter[starts_at__gte]": "어제"}, headers=HANBIT)
    assert bad.status_code == 400 and bad.json()["error"] == "invalid_filter"
    # 허용하지 않은 조회(`memo__gte`)는 허용 목록 밖과 같은 오류
    memo = director.get("/api/bookings", {"filter[memo__gte]": "a"}, headers=HANBIT)
    assert memo.status_code == 400


def test_natural_language_search_keeps_only_allowed_filters(seeded: None) -> None:
    director = browser("director")
    fallback = write(director, "post", "/api/bookings/search", {"text": "가상 학생 김"})
    assert fallback.status_code == 200
    assert fallback.json()["query"] == {"q": "가상 학생 김"}
    assert set(fallback.json()) == {"query", "ai_run"}  # spec/openapi/core.yaml 200 응답

    scripted = FakeProvider().script(
        LlmResponse(
            text='{"status": "requested", "memo": "x", "student__phone": "010"}',
            usage=Usage(input=1, output=1),
            model="demo-small",
            json={"status": "requested", "memo": "x", "student__phone": "010"},
        )
    )
    with llm_provider.override({"fake": scripted}):
        found = write(director, "post", "/api/bookings/search", {"text": "확정 안 된 예약"})
    assert found.json()["query"] == {"filter": {"status": "requested"}}
    assert write(director, "post", "/api/bookings/search", {"text": " "}).status_code == 400
    anon = Client()
    assert anon.post("/api/bookings/search", {}, headers=HANBIT).status_code in (401, 403)


def test_demo_fake_ai_turns_common_sentences_into_list_filters(seeded: None, demo_ai: None) -> None:
    director = browser("director")
    cancelled = write(director, "post", "/api/bookings/search", {"text": "취소된 예약"})
    assert cancelled.json()["query"] == {"filter": {"status": "cancelled"}}
    listed = director.get("/api/bookings", {"filter[status]": "cancelled"}, headers=HANBIT)
    assert listed.json()["total"] == 1  # 가상 학생 정
    # 이번 주(월~일) 취소 — 이름 검색(`q`)이 아니라 조건으로 돌아온다
    week = write(director, "post", "/api/bookings/search", {"text": "이번 주 취소된 예약"})
    assert week.json()["query"] == {
        "filter": {
            "status": "cancelled",
            "starts_at__gte": "2026-11-23",
            "starts_at__lte": "2026-11-29T23:59:59",
        }
    }


def test_next_action_only_for_remind_scope_and_makes_pending_draft(seeded: None) -> None:
    owner = browser("owner")
    requested = owner.get(
        "/api/bookings", {"filter[status]": "requested", "sort": "student__name"}, headers=HANBIT
    ).json()["items"]
    # 시드가 이미 미납 초안을 올렸다 — 열린 초안이 있으면 후보가 없다.
    first = requested[0]["id"]
    assert owner.get(f"/api/bookings/{first}/next", headers=HANBIT).json()["data"] == []
    pending = owner.get("/kit/ai/proposals", {"filter[status]": "pending"}, headers=HANBIT).json()
    target = next(p for p in pending["data"] if p["target"]["id"] == str(first))
    done = write(owner, "post", f"/kit/ai/proposals/{target['id']}/reject", {"note": "직접 연락"})
    assert done.status_code == 200
    actions = owner.get(f"/api/bookings/{first}/next", headers=HANBIT).json()["data"]
    assert [a["key"] for a in actions] == ["remind_unpaid"]

    # 강사(booking.remind 없음): 후보도 없고, 직접 불러도 403.
    teacher = browser("teacher")
    assert teacher.get(f"/api/bookings/{first}/next", headers=HANBIT).json()["data"] == []
    denied = write(teacher, "post", f"/api/bookings/{first}/next/remind_unpaid", {})
    assert denied.status_code == 403

    made = write(owner, "post", f"/api/bookings/{first}/next/remind_unpaid", {})
    assert made.status_code == 201
    assert made.json()["status"] == "pending" and made.json()["ai_draft"] is True
    assert owner.get(f"/api/bookings/{first}/next", headers=HANBIT).json()["data"] == []
    unknown = write(owner, "post", f"/api/bookings/{first}/next/delete_all", {})
    assert unknown.status_code == 404


def test_automation_entrances_follow_ai_scopes(seeded: None) -> None:
    viewer = browser("viewer")
    for path in ("/kit/ai/rules", "/kit/ai/connections", "/kit/ai/proposals"):
        assert viewer.get(path, headers=HANBIT).status_code == 403, path
    director = browser("director")
    rule = director.get("/kit/ai/rules", headers=HANBIT).json()["data"][0]
    teacher = browser("teacher")
    off = write(teacher, "patch", f"/kit/ai/rules/{rule['id']}", {"enabled": False})
    assert off.status_code == 403
    connections = director.get("/kit/ai/connections", headers=HANBIT).json()["data"]
    assert {c["kind"] for c in connections} >= {"notify", "ai"}
    # V2 — 연결·규칙은 사람 읽는 이름과 권한 범위(할 수 있는 일)를 함께 준다.
    email = next(c for c in connections if c["kind"] == "notify" and c["name"] == "email")
    assert (email["label"], email["kind_label"], email["status_label"]) == (
        "이메일",
        "알림",
        "연결됨",
    )
    assert email["abilities"] == ["이메일로 알림 보내기"]
    ai = next(c for c in connections if c["kind"] == "ai")
    assert ai["label"] == "시험용 AI" and ai["status_label"] == "시험 연결"
    assert "결석 연락 문안 작성" in ai["abilities"]
    absent = next(
        r
        for r in director.get("/kit/ai/rules", headers=HANBIT).json()["data"]
        if r["trigger"] == "booking.absent"
    )
    assert (absent["trigger_label"], absent["purpose_label"], absent["action_label"]) == (
        "결석 처리 시",
        "결석 연락 문안",
        "보호자에게 결석 연락 발송",
    )
    # 규칙 owner(원장 director)는 자기 규칙 초안을 승인하지 못하고, owner 계정은 승인한다.
    pid = director.get("/kit/ai/proposals", {"filter[status]": "pending"}, headers=HANBIT).json()[
        "data"
    ][0]["id"]
    assert write(director, "post", f"/kit/ai/proposals/{pid}/approve", {}).status_code == 403
    approved = write(browser("owner"), "post", f"/kit/ai/proposals/{pid}/approve", {})
    assert approved.status_code == 200 and approved.json()["status"] == "executed"


def test_demo_clock_starts_at_demo_now_and_keeps_moving(monkeypatch: pytest.MonkeyPatch) -> None:
    import time

    from booking.clock import DemoClock

    monkeypatch.setenv("DEMO_NOW", "2026-11-28T18:00:00+09:00")
    # clock-allow — 데모 시계가 프로세스 시작의 실제 시각에서 흐른다
    monkeypatch.setenv("DEMO_STARTED", str(time.time() - 5))
    first = DemoClock().now()
    assert NOW + timedelta(seconds=4) < first < NOW + timedelta(seconds=60)
    # 멈춘 시계는 ULID·감사 순서를 무작위로 만든다(같은 밀리초).
    assert DemoClock().now() >= first
