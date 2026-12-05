"""데모 가짜 AI — 흔한 검색 문장을 목록 조건으로 바꾸는 표(DB 없음)."""

from datetime import date

import pytest
from booking.demo_ai import interpret

SATURDAY = date(2026, 11, 28)  # 이번 주 = 11-23(월) ~ 11-29(일)
GTE, LTE = "starts_at__gte", "starts_at__lte"


@pytest.mark.parametrize(
    ("text", "want"),
    [
        ("취소된 예약", {"status": "cancelled"}),
        ("확정된 예약", {"status": "confirmed"}),
        ("확정 대기 예약", {"status": "requested"}),
        ("확정 안 된 예약", {"status": "requested"}),
        ("미납 예약", {"status": "requested"}),
        ("만료된 예약", {"status": "expired"}),
        ("오늘 예약", {GTE: "2026-11-28", LTE: "2026-11-28T23:59:59"}),
        ("내일 수업", {GTE: "2026-11-29", LTE: "2026-11-29T23:59:59"}),
        ("어제 취소", {"status": "cancelled", GTE: "2026-11-27", LTE: "2026-11-27T23:59:59"}),
        (
            "이번 주 취소된 예약",
            {"status": "cancelled", GTE: "2026-11-23", LTE: "2026-11-29T23:59:59"},
        ),
        ("이번주 확정", {"status": "confirmed", GTE: "2026-11-23", LTE: "2026-11-29T23:59:59"}),
        ("다음 주 예약", {GTE: "2026-11-30", LTE: "2026-12-06T23:59:59"}),
        ("지난 주 예약", {GTE: "2026-11-16", LTE: "2026-11-22T23:59:59"}),
        ("이번 달 취소", {"status": "cancelled", GTE: "2026-11-01", LTE: "2026-11-30T23:59:59"}),
        ("가상 학생 김", {}),  # 못 읽으면 비운다 — 부르는 쪽이 검색어(`q`)로 쓴다
        ("", {}),
    ],
)
def test_common_sentences_become_filters(text: str, want: dict[str, str]) -> None:
    assert interpret(text, SATURDAY) == want


def test_a_sunday_still_belongs_to_the_week_that_ends_on_it() -> None:
    sunday = date(2026, 12, 6)
    got = interpret("이번 주 취소된 예약", sunday)
    assert (got[GTE], got[LTE]) == ("2026-11-30", "2026-12-06T23:59:59")
