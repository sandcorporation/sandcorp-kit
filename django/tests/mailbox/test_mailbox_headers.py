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


def test_headers_over_the_limit_stop_at_the_first_one_that_does_not_fit(box: Mailbox) -> None:
    start = box.clock.at
    block = "x" * 1000
    many = tuple((f"X-Pad-{i:03d}", block) for i in range(100))
    box.mail("h4", start + timedelta(seconds=30), headers=many)
    (head,) = delta(box.line(), INBOX, since=start).items
    assert head.headers_truncated is True
    names = [name for name, _ in head.headers]
    assert names[:2] == ["Message-ID", "In-Reply-To"]
    assert names[2:] == [f"X-Pad-{i:03d}" for i in range(len(names) - 2)]  # 앞쪽만, 순서대로
    used = sum(len(name.encode()) + len(value.encode()) for name, value in head.headers)
    assert used <= HEADERS_BYTE_LIMIT
    assert 60 < len(names) < 100  # 약 64 개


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
