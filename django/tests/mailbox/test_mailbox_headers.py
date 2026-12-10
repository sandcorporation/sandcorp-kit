"""받기 머리의 `headers`·`sender_name`(#357) — `delta`·`get_message` 의 `MessageHead` 가
`internetMessageHeaders` 원문(이름·값, 순서·중복 유지, 상한 `HEADERS_BYTE_LIMIT`)과
보낸 이의 표시 이름을 싣는다. 입구 표 칸: 「보내기·조회」 열(읽기)."""

from __future__ import annotations

import json
from datetime import timedelta

import pytest

from sandcorp_kit.mailbox.provider import HEADERS_BYTE_LIMIT
from sandcorp_kit.mailbox.providers import _head
from sandcorp_kit.mailbox.service import delta, get_message
from tests.mailbox.conftest import INBOX, Mailbox
from tests.mailbox.flow import RECORDED

pytestmark = pytest.mark.django_db

HEADERS = (
    ("Received", "from relay-2 by mx"),
    ("Auto-Submitted", "auto-replied"),
    ("Received", "from relay-1 by mx"),
    ("Delivered-To", "inquiry@example.com"),
    ("References", "<z0@example.com> <a1@example.com>"),
)


def test_delta_and_get_message_carry_the_headers_and_the_sender_name(box: Mailbox) -> None:
    start = box.clock.at
    provider_id = box.mail(
        "h1", start + timedelta(seconds=30), headers=HEADERS, sender_name="김고객"
    )
    (head,) = delta(box.line(), INBOX, since=start).items
    for found in (head, get_message(box.line(), provider_id).head):
        assert found.sender_name == "김고객"
        assert found.headers_truncated is False
        values = {name.lower(): value for name, value in found.headers}
        assert values["auto-submitted"] == "auto-replied"
        assert values["delivered-to"] == "inquiry@example.com"
        assert values["references"] == "<z0@example.com> <a1@example.com>"
        assert found.in_reply_to == "<a1@example.com>"  # 기존 칸은 그대로


def test_headers_keep_the_original_order_and_repeats(box: Mailbox) -> None:
    start = box.clock.at
    box.mail("h2", start + timedelta(seconds=30), headers=HEADERS)
    (head,) = delta(box.line(), INBOX, since=start).items
    assert head.headers == (
        ("Message-ID", "<h2@example.com>"),
        ("In-Reply-To", "<a1@example.com>"),
        *HEADERS,
    )


def test_a_mail_without_extra_headers_has_the_standard_ones_and_the_recorded_name(
    box: Mailbox,
) -> None:
    start = box.clock.at
    box.mail("h3", start + timedelta(seconds=30), in_reply_to=None)
    (head,) = delta(box.line(), INBOX, since=start).items
    assert head.headers == (("Message-ID", "<h3@example.com>"),)
    assert head.sender_name == "Adele Vance"


def test_the_recorded_message_is_read_header_for_header() -> None:
    recorded = json.loads((RECORDED / "microsoft" / "message.json").read_text("utf-8"))
    head = _head(recorded)
    assert head is not None
    assert head.sender_name == "Adele Vance"
    assert [name for name, _ in head.headers] == [
        "Received",
        "Message-ID",
        "In-Reply-To",
        "References",
        "Delivered-To",
        "Auto-Submitted",
        "Precedence",
        "List-Id",
        "Received",
    ]
    assert dict(head.headers)["Auto-Submitted"] == "auto-replied"


def test_the_limit_counts_utf8_bytes_not_characters(box: Mailbox) -> None:
    """한글은 글자 하나가 3바이트 — 글자 수로 세면 100개가 모두 들어가지만 바이트로 세면 72개."""
    start = box.clock.at
    block = "가" * 300  # 300자 = 900바이트
    many = tuple((f"X-Pad-{i:03d}", block) for i in range(100))
    box.mail("h4", start + timedelta(seconds=30), headers=many)
    (head,) = delta(box.line(), INBOX, since=start).items
    assert head.headers_truncated is True
    names = [name for name, _ in head.headers]
    assert names[:2] == ["Message-ID", "In-Reply-To"]
    assert names[2:] == [f"X-Pad-{i:03d}" for i in range(72)]  # 앞쪽만, 순서대로
    used = sum(len(name.encode()) + len(value.encode()) for name, value in head.headers)
    chars = sum(len(name) + len(value) for name, value in head.headers)
    assert used <= HEADERS_BYTE_LIMIT < used + 9 + 900  # 73째는 바이트로 넘는다
    assert chars < used // 2  # 글자 수 기준이었다면 한참 남는다


STANDARD = (
    len("Message-ID") + len("<h5@example.com>") + len("In-Reply-To") + len("<a1@example.com>")
)


def test_headers_exactly_at_the_byte_limit_are_kept_and_one_byte_more_is_cut(
    box: Mailbox,
) -> None:
    start = box.clock.at
    room = HEADERS_BYTE_LIMIT - STANDARD - len("X-Big")
    value = "가" * (room // 3) + "a" * (room % 3)  # 바이트 합이 정확히 상한
    assert len(value.encode()) == room
    box.mail("h5", start + timedelta(seconds=30), headers=(("X-Big", value),))
    box.mail("h6", start + timedelta(seconds=31), headers=(("X-Big", value + "a"),))
    exact, over = delta(box.line(), INBOX, since=start).items
    assert exact.headers_truncated is False and exact.headers[-1] == ("X-Big", value)
    assert over.headers_truncated is True
    assert [name for name, _ in over.headers] == ["Message-ID", "In-Reply-To"]  # 큰 머리만 빠진다


def test_a_page_of_fifty_mails_with_big_headers_stays_inside_the_read_limit(box: Mailbox) -> None:
    """쪽 크기 50통 × 머리 상한 근처 — 읽기 한도(16MB) 안이라 `too_large` 로 막히지 않는다."""
    start = box.clock.at
    pad = (("X-Pad", "y" * 60_000),)
    for number in range(50):
        box.mail(f"big{number}", start + timedelta(seconds=30 + number), headers=pad)
    page = delta(box.line(), INBOX, since=start)
    assert len(page.items) == 50
    assert all(not head.headers_truncated for head in page.items)
    assert page.more is False
