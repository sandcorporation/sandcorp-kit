"""반송·보낸편지함 찾기와 Graph 답장 — `find_dsn`·`find_sent`·`send_mime(reply_to=)`
(spec/modules/mailbox.md 「공급자 API 감쌈」「오류 가름」).

핵심은 보내기 응답을 잃어도(효과 미상) 앱이 보낸 편지함에서 보낸 메일을 찾아 판정할 수 있는 것.
입구 표 칸: 「보내기·조회」 열(테넌트·스코프·갱신 잠금·오류 가름·비밀 없음)."""

from __future__ import annotations

import base64
import json
import logging
from datetime import datetime, timedelta
from typing import cast

import pytest

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import (
    FeatureUnavailable,
    NeedsHuman,
    NotFound,
    NotPermitted,
    Rejected,
    Transient,
)
from sandcorp_kit.core.ops import system_principal
from sandcorp_kit.core.outbound import Limits
from sandcorp_kit.mailbox.models import MailConnection
from sandcorp_kit.mailbox.provider import MessageHead
from sandcorp_kit.mailbox.providers import _read_dsn
from sandcorp_kit.mailbox.service import delta, disconnect, find_dsn, find_sent, send_mime
from sandcorp_kit.mailbox.testing import FakeProviders, dsn_mime
from tests.mailbox.conftest import INBOX, Mailbox, Sites
from tests.mailbox.flow import connect
from tests.vectors import VECTORS

MIME = (
    b"From: adele.vance@example.com\r\nTo: kim@example.com\r\nSubject: Re: hello\r\n"
    b"Message-ID: <r1@example.com>\r\nIn-Reply-To: <m1@example.com>\r\nMIME-Version: 1.0\r\n"
    b"Content-Type: text/plain; charset=utf-8\r\n\r\nbody\r\n"
)
HOUR = timedelta(hours=1)


def window(box: Mailbox) -> tuple[datetime, datetime]:
    return (box.clock.at - HOUR, box.clock.at + HOUR)


def sent_ids(found: list[MessageHead]) -> list[str]:
    return [head.message_id for head in found]


# --- find_dsn ---


def test_dsn_zero_one_and_many(box: Mailbox) -> None:
    since = box.clock.at - HOUR
    box.mail("plain", box.clock.at)  # 보고가 아닌 메일
    assert find_dsn(box.line(), since) == []
    box.fakes.put_dsn("adele", INBOX, received_at=box.clock.at)
    (one,) = find_dsn(box.line(), since)
    assert (one.original_message_id, one.original_in_reply_to) == (
        "<orig1@example.com>",
        "<a1@example.com>",
    )
    assert (one.original_to, one.failed) == (("nobody@example.net",), ("nobody@example.net",))
    box.fakes.put_dsn(
        "adele",
        INBOX,
        received_at=box.clock.at - timedelta(minutes=5),
        original_to=("a@example.net", "b@example.net"),
        original_message_id="<orig0@example.com>",
        original_in_reply_to=None,
        failed=("a@example.net", "b@example.net"),
        original="full",
    )
    older, newer = find_dsn(box.line(), since)
    assert (older.original_message_id, older.original_in_reply_to) == ("<orig0@example.com>", "")
    assert older.original_to == older.failed == ("a@example.net", "b@example.net")
    assert newer.original_message_id == "<orig1@example.com>"


def test_dsn_is_limited_to_the_window_and_skips_reports_without_an_original(box: Mailbox) -> None:
    box.fakes.put_dsn("adele", INBOX, received_at=box.clock.at - timedelta(days=2))
    box.fakes.put_dsn("adele", INBOX, received_at=box.clock.at, original="none")
    assert find_dsn(box.line(), box.clock.at - HOUR) == []
    assert len(find_dsn(box.line(), box.clock.at - timedelta(days=3))) == 1


def test_dsn_follows_every_page(box: Mailbox) -> None:
    box.fakes.page_size = 2
    for number in range(5):
        box.fakes.put_dsn(
            "adele",
            INBOX,
            received_at=box.clock.at + timedelta(minutes=number),
            original_message_id=f"<o{number}@example.com>",
        )
    found = find_dsn(box.line(), box.clock.at - HOUR)
    assert [report.original_message_id for report in found] == [
        f"<o{number}@example.com>" for number in range(5)
    ]


def test_dsn_parser_reads_headers_or_full_original_and_ignores_other_mail() -> None:
    head = MessageHead("id", "", "", "", (), "", None)
    for kind in ("headers", "full"):
        raw = dsn_mime(
            to=("x@example.net",),
            message_id="<o@example.com>",
            in_reply_to="<p@example.com>",
            failed=("x@example.net",),
            original=kind,
        )
        report = _read_dsn(head, raw)
        assert report is not None
        assert (report.original_message_id, report.original_in_reply_to) == (
            "<o@example.com>",
            "<p@example.com>",
        )
    assert _read_dsn(head, MIME) is None  # 보고가 아닌 메일


# --- find_sent ---


def test_sent_zero_one_and_more_than_one(box: Mailbox) -> None:
    now = box.clock.at
    query = {"to": "kim@example.com", "in_reply_to": "<m1@example.com>", "window": window(box)}
    assert find_sent(box.line(), **query) == []  # type: ignore[arg-type]
    box.fakes.put_sent(
        "adele", message_id="<s1@example.com>", sent_at=now, in_reply_to="<m1@example.com>"
    )
    assert sent_ids(find_sent(box.line(), **query)) == ["<s1@example.com>"]  # type: ignore[arg-type]
    box.fakes.put_sent(
        "adele",
        message_id="<s2@example.com>",
        sent_at=now - timedelta(minutes=1),
        in_reply_to="<m1@example.com>",
    )
    assert sent_ids(find_sent(box.line(), **query)) == [  # type: ignore[arg-type]
        "<s2@example.com>",
        "<s1@example.com>",
    ]  # 둘 다 — 판정은 앱, 보낸 시각 오름차순


def test_sent_filters_by_recipient_reply_header_conversation_and_window(box: Mailbox) -> None:
    now = box.clock.at
    box.fakes.put_sent(
        "adele",
        message_id="<hit@example.com>",
        sent_at=now,
        to=("Kim@Example.com", "lee@example.com"),
        in_reply_to="<m1@example.com>",
        conversation_id="AAQkA=",
    )
    box.fakes.put_sent("adele", message_id="<other-to@example.com>", sent_at=now, to=("x@y.com",))
    box.fakes.put_sent(
        "adele", message_id="<other-reply@example.com>", sent_at=now, in_reply_to="<z@example.com>"
    )
    box.fakes.put_sent(
        "adele", message_id="<other-conv@example.com>", sent_at=now, conversation_id="AAQkB="
    )
    box.fakes.put_sent("adele", message_id="<late@example.com>", sent_at=now + timedelta(days=1))
    box.fakes.put_sent("adele", message_id="<early@example.com>", sent_at=now - timedelta(days=1))
    line = box.line()
    both = find_sent(
        line,
        to="kim@example.com",
        in_reply_to="<m1@example.com>",
        conversation_id="AAQkA=",
        window=window(box),
    )
    assert sent_ids(both) == ["<hit@example.com>"]
    by_to = find_sent(line, to="kim@example.com", window=window(box))
    assert sent_ids(by_to) == [
        "<hit@example.com>",
        "<other-reply@example.com>",
        "<other-conv@example.com>",
    ]
    assert (
        find_sent(line, to="kim@example.com", in_reply_to="<none@example.com>", window=window(box))
        == []
    )
    assert find_sent(line, to="nobody@example.com", window=window(box)) == []


def test_sent_follows_every_page(box: Mailbox) -> None:
    box.fakes.page_size = 2
    for number in range(5):
        box.fakes.put_sent(
            "adele",
            message_id=f"<s{number}@example.com>",
            sent_at=box.clock.at + timedelta(seconds=number),
        )
    found = find_sent(box.line(), to="kim@example.com", window=window(box))
    assert sent_ids(found) == [f"<s{number}@example.com>" for number in range(5)]


def test_sent_matches_the_recipient_in_to_cc_or_bcc(box: Mailbox) -> None:
    at = box.clock.at
    box.fakes.put_sent("adele", message_id="<in-to@example.com>", sent_at=at)
    box.fakes.put_sent(
        "adele",
        message_id="<in-cc@example.com>",
        sent_at=at,
        to=("lee@example.com",),
        cc=("Kim@Example.com",),
    )
    box.fakes.put_sent(
        "adele",
        message_id="<in-bcc@example.com>",
        sent_at=at,
        to=("lee@example.com",),
        bcc=("kim@example.com",),
    )
    box.fakes.put_sent(
        "adele",
        message_id="<elsewhere@example.com>",
        sent_at=at,
        to=("lee@example.com",),
        cc=("park@example.com",),
    )
    found = find_sent(box.line(), to="kim@example.com", window=window(box))
    assert sorted(sent_ids(found)) == [
        "<in-bcc@example.com>",
        "<in-cc@example.com>",
        "<in-to@example.com>",
    ]
    assert find_sent(box.line(), to="nobody@example.com", window=window(box)) == []


def test_dsn_follows_past_the_page_cap_but_sent_stops_at_it(
    box: Mailbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    """「끝까지 이어받기」는 DSN 찾기 — 쪽 상한은 보낸편지함 찾기만 갖는다."""
    monkeypatch.setattr("sandcorp_kit.mailbox.providers._SEARCH_PAGES", 2)
    box.fakes.page_size = 1
    for number in range(4):
        box.fakes.put_dsn(
            "adele",
            INBOX,
            received_at=box.clock.at + timedelta(minutes=number),
            original_message_id=f"<o{number}@example.com>",
        )
        box.fakes.put_sent("adele", message_id=f"<s{number}@example.com>", sent_at=box.clock.at)
    assert len(find_dsn(box.line(), box.clock.at - HOUR)) == 4  # 넉 쪽 — 상한(2)을 넘어도 받는다
    with pytest.raises(Rejected):  # `too_many_pages`
        find_sent(box.line(), to="kim@example.com", window=window(box))


def test_big_graph_replies_beyond_the_api_limit_are_read(box: Mailbox) -> None:
    """한 쪽·`$value` 가 1MB(`Limits.API`)를 넘어도 읽는다 — 넘으면 같은 쪽에서 영원히 막힌다."""
    heavy = "x" * 1_200_000
    folder = box.fakes.folders[box.fakes.accounts["adele"]][INBOX]
    box.mail("big", box.clock.at)
    headers = cast(list[dict[str, str]], folder.mails[-1]["internetMessageHeaders"])
    headers.append({"name": "X-Heavy", "value": heavy})
    page = delta(box.line(), INBOX, since=box.clock.at - HOUR)
    assert [head.message_id for head in page.items] == ["<big@example.com>"]
    provider_id = box.fakes.put_dsn("adele", INBOX, received_at=box.clock.at)
    box.fakes.raw[provider_id] += b"\r\n" + heavy.encode()  # 맺음 뒤 덧붙은 부분 — 파서는 무시한다
    assert len(find_dsn(box.line(), box.clock.at - HOUR)) == 1


def test_a_report_too_big_to_read_is_skipped_and_the_others_still_come(
    box: Mailbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "sandcorp_kit.mailbox.providers._READ_LIMITS", Limits(3.0, 30.0, 64 * 1024, 0)
    )
    huge = box.fakes.put_dsn(
        "adele", INBOX, received_at=box.clock.at, original_message_id="<huge@example.com>"
    )
    box.fakes.raw[huge] += b"\r\n" + b"x" * (128 * 1024)
    box.fakes.put_dsn(
        "adele",
        INBOX,
        received_at=box.clock.at + timedelta(minutes=1),
        original_message_id="<small@example.com>",
    )
    found = find_dsn(box.line(), box.clock.at - HOUR)
    assert [report.original_message_id for report in found] == ["<small@example.com>"]


def test_a_send_that_timed_out_is_found_in_the_sent_folder(box: Mailbox) -> None:
    box.fakes.tamper["send_reply_lost"] = True  # 보냈지만 응답이 끊겼다
    with pytest.raises(NeedsHuman) as unknown:
        send_mime(box.line(), MIME)
    assert unknown.value.code == "mailbox_send_unknown"
    found = find_sent(
        box.line(), to="kim@example.com", in_reply_to="<m1@example.com>", window=window(box)
    )
    assert sent_ids(found) == ["<r1@example.com>"]
    assert len(box.fakes.sent) == 1  # 다시 보내지 않았다
    # 요청이 가기도 전에 끊기면(연결 실패) 보내지 않았고 보낸편지함에도 없다
    box.fakes.tamper["network_down"] = True
    with pytest.raises(Transient):
        send_mime(box.line(), MIME)
    assert len(find_sent(box.line(), to="kim@example.com", window=window(box))) == 1


def test_window_must_be_aware_and_ordered(box: Mailbox) -> None:
    start, end = window(box)
    with pytest.raises(Rejected) as backwards:
        find_sent(box.line(), to="kim@example.com", window=(end, start))
    assert backwards.value.code == "invalid_args"
    with pytest.raises(Rejected):
        find_sent(box.line(), to="kim@example.com", window=(datetime(2026, 1, 1), end))
    with pytest.raises(Rejected):
        find_dsn(box.line(), datetime(2026, 1, 1))
    with pytest.raises(Rejected):
        find_sent(box.line(), to=" ", window=(start, end))
    assert box.fakes.delta_log == []


# --- Graph 답장 ---


def test_reply_goes_to_the_reply_endpoint_and_stays_in_the_conversation(box: Mailbox) -> None:
    original = box.mail("m1", box.clock.at, conversation_id="AAQkConvA=")
    assert send_mime(box.line(), MIME, reply_to=original) is None
    (sent,) = box.fakes.sent
    assert sent.reply_to == original
    assert sent.content_type.startswith("text/plain")
    paths = [call.target for call in box.fakes.calls]
    assert any(path.endswith(f"/messages/{original.replace('=', '%3D')}/reply") for path in paths)
    assert not any(path.endswith("/me/sendMail") for path in paths[-2:])
    (found,) = find_sent(
        box.line(), to="kim@example.com", conversation_id="AAQkConvA=", window=window(box)
    )
    assert found.message_id == "<r1@example.com>"
    assert base64.b64decode(base64.b64encode(sent.mime)) == MIME


def test_reply_without_reply_to_still_uses_send_mail(box: Mailbox) -> None:
    send_mime(box.line(), MIME)
    assert not any("/reply" in call.target for call in box.fakes.calls)
    assert box.fakes.sent[0].reply_to is None


def test_reply_to_a_missing_message_is_rejected_and_the_state_stays(box: Mailbox) -> None:
    box.fakes.open_reply_route("AAMkNoSuchMessage=")  # 공급자: 404 ErrorItemNotFound
    with pytest.raises(Rejected) as caught:
        send_mime(box.line(), MIME, reply_to="AAMkNoSuchMessage=")
    assert caught.value.code == "mailbox_bad_request"
    assert (box.line().status, box.fakes.sent) == ("connected", [])


def test_a_reply_with_a_lost_answer_is_unknown_and_findable(box: Mailbox) -> None:
    original = box.mail("m1", box.clock.at)
    box.fakes.tamper["send_reply_lost"] = True
    with pytest.raises(NeedsHuman) as unknown:
        send_mime(box.line(), MIME, reply_to=original)
    assert unknown.value.code == "mailbox_send_unknown"
    found = find_sent(
        box.line(), to="kim@example.com", in_reply_to="<m1@example.com>", window=window(box)
    )
    assert sent_ids(found) == ["<r1@example.com>"]


def test_reply_needs_only_the_send_scope(sites: Sites, fakes: FakeProviders) -> None:
    connect(sites.staff("mailbox.manage"), fakes)  # Mail.Read 없는 줄
    fakes.put_folder("adele", INBOX)
    original = fakes.put_mail(
        "adele", INBOX, message_id="<m1@example.com>", received_at=datetime(2026, 1, 1).astimezone()
    )
    with with_tenant(sites.hanbit):
        line = MailConnection.objects.get()
        assert send_mime(line, MIME, reply_to=original) is None
        with pytest.raises(FeatureUnavailable) as no_read:  # 찾기는 읽기 — Mail.Read 가 있어야
            find_sent(line, to="kim@example.com", window=(fakes_at(), fakes_at()))
    assert no_read.value.code == "mailbox_no_read"


def fakes_at() -> datetime:
    return datetime(2026, 1, 1).astimezone()


def test_a_google_line_ignores_reply_to_and_cannot_search(
    sites: Sites, fakes: FakeProviders
) -> None:
    connect(sites.staff("mailbox.manage"), fakes, account="gina", provider="google")
    with with_tenant(sites.hanbit):
        line = MailConnection.objects.get()
        before = len(fakes.calls)
        send_mime(line, MIME, reply_to="whatever")
        sent_calls = [call.target for call in fakes.calls[before:]]
        assert any(path.endswith("/messages/send") for path in sent_calls)
        assert not any("reply" in path for path in sent_calls)
        before = len(fakes.calls)
        with pytest.raises(FeatureUnavailable):
            find_dsn(line, fakes_at())
        with pytest.raises(FeatureUnavailable):
            find_sent(line, to="kim@example.com", window=(fakes_at(), fakes_at()))
        assert len(fakes.calls) == before


# --- 입구: 테넌트·상태·오류 가름·비밀 ---


def test_dead_or_foreign_lines_make_no_search_call(box: Mailbox, sites: Sites) -> None:
    line = box.line()
    before = len(box.fakes.calls)
    with with_tenant(sites.dasom):
        with pytest.raises(NotFound):
            find_dsn(line, box.clock.at - HOUR)
        with pytest.raises(NotFound):
            find_sent(line, to="kim@example.com", window=window(box))
    disconnect(system_principal("cli:test", "cli"), line.pk)
    with pytest.raises(NotPermitted) as gone:
        find_sent(line, to="kim@example.com", window=window(box))
    assert gone.value.code == "mailbox_disconnected"
    with pytest.raises(NotPermitted):
        find_dsn(line, box.clock.at - HOUR)
    assert len(box.fakes.calls) == before  # Microsoft 끊기는 철회 호출도 없다


def test_searches_map_errors_like_every_read(box: Mailbox) -> None:
    calls = box.fakes.token_calls
    box.fakes.tamper["read_status"] = 401
    assert find_sent(box.line(), to="kim@example.com", window=window(box)) == []
    assert box.fakes.token_calls == calls + 1  # 401 → 강제 갱신 한 번 → 같은 호출
    box.fakes.tamper.update(read_status=429, retry_after=30)
    with pytest.raises(Transient) as slow:
        find_dsn(box.line(), box.clock.at - HOUR)
    assert slow.value.retry_after == 30
    box.fakes.tamper["read_fail"] = True
    with pytest.raises(Transient):
        find_sent(box.line(), to="kim@example.com", window=window(box))
    box.fakes.tamper["read_status"] = 403
    with pytest.raises(NotPermitted):
        find_dsn(box.line(), box.clock.at - HOUR)
    assert (box.line().status, box.line().reason) == ("needs_reconnect", "forbidden")
    assert AuditEvent.objects.filter(action="mailbox.invalidated").count() == 1


def test_searches_and_replies_leave_no_token_behind(
    box: Mailbox, caplog: pytest.LogCaptureFixture
) -> None:
    line = box.line()
    secrets = (line.access_token, line.refresh_token)
    original = box.mail("m1", box.clock.at)
    box.fakes.put_dsn("adele", INBOX, received_at=box.clock.at)
    caplog.set_level(logging.DEBUG)
    send_mime(box.line(), MIME, reply_to=original)
    find_dsn(box.line(), box.clock.at - HOUR)
    box.fakes.tamper["read_status"] = 500
    with pytest.raises(Transient) as caught:
        find_sent(box.line(), to="kim@example.com", window=window(box))
    text = caplog.text + str(caught.value) + repr(caught.value)
    text += "".join(str(event.meta) for event in AuditEvent.objects.all())
    assert not any(secret in text for secret in secrets)


def test_dsn_vectors() -> None:
    """spec/vectors/mailbox/dsn-report.json — 언어 중립 벡터: 보고 MIME → 원 메일 머리."""
    cases = json.loads((VECTORS / "mailbox" / "dsn-report.json").read_text())["cases"]
    head = MessageHead("id", "", "", "", (), "", None)
    for case in cases:
        report = _read_dsn(head, "\r\n".join(case["mime"]).encode())
        if case["expect"] is None:
            assert report is None, case["name"]
            continue
        assert report is not None, case["name"]
        got = {
            "original_message_id": report.original_message_id,
            "original_in_reply_to": report.original_in_reply_to,
            "original_to": list(report.original_to),
            "failed": list(report.failed),
        }
        assert got == case["expect"], case["name"]
