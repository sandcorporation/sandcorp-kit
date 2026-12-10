"""받기 길 — `list_folders`·`delta`·`ack_delta`·`get_message`·관리 명령 `poll`
(spec/modules/mailbox.md 「공급자 API 감쌈」「오류 가름」).

핵심은 메일을 잃지 않는 것(최소 한 번): 시작점은 `ack_delta` 가 쓸 때까지 그대로라 앱이 처리하다
실패하면 같은 메일을 다시 받고, 시작점이 만료돼도 `GAP_DAYS` 만큼은 메운다.
입구 표 칸: 「보내기·조회」 열(테넌트·스코프·갱신 잠금·오류 가름), 「관리 명령」 열(`poll`)."""

from __future__ import annotations

import logging
from datetime import timedelta
from io import StringIO
from unittest import mock

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import FeatureUnavailable, NotFound, NotPermitted, Rejected, Transient
from sandcorp_kit.core.ops import system_principal
from sandcorp_kit.mailbox import conf
from sandcorp_kit.mailbox.models import MailConnection
from sandcorp_kit.mailbox.service import (
    ack_delta,
    delta,
    disconnect,
    get_message,
    list_folders,
)
from sandcorp_kit.mailbox.testing import FakeProviders
from tests.mailbox.conftest import INBOX, SENT, Mailbox, Sites
from tests.mailbox.flow import connect

pytestmark = pytest.mark.django_db


def ids(page_items: object) -> list[str]:
    return [head.message_id for head in page_items]  # type: ignore[attr-defined]


def delta_filters(fakes: FakeProviders) -> list[str | None]:
    return [query.get("$filter") for _, query in fakes.delta_log]


# --- 읽을 수 없는 줄 ---


def test_a_google_line_cannot_read_and_nothing_is_called(
    sites: Sites, fakes: FakeProviders
) -> None:
    connect(sites.staff("mailbox.manage"), fakes, "gina", provider="google")
    calls = len(fakes.calls)
    with with_tenant(sites.hanbit):
        line = MailConnection.objects.get()
        for read in (
            lambda: list_folders(line),
            lambda: delta(line, "inbox"),
            lambda: get_message(line, "id"),
        ):
            with pytest.raises(FeatureUnavailable) as caught:
                read()
            assert caught.value.code == "mailbox_no_read"
    assert len(fakes.calls) == calls
    assert not MailConnection._base_manager.get().cursors


def test_a_microsoft_line_without_mail_read_cannot_read(sites: Sites, fakes: FakeProviders) -> None:
    connect(sites.staff("mailbox.manage"), fakes)
    calls = len(fakes.calls)
    with with_tenant(sites.hanbit):
        line = MailConnection.objects.get()
        with pytest.raises(FeatureUnavailable) as caught:
            list_folders(line)
        assert caught.value.code == "mailbox_no_read"
        with pytest.raises(FeatureUnavailable):
            delta(line, "inbox")
    assert len(fakes.calls) == calls


def test_reads_of_a_dead_or_foreign_line_make_no_call(box: Mailbox, sites: Sites) -> None:
    line = box.line()
    with with_tenant(sites.dasom), pytest.raises(NotFound):  # 다른 테넌트 줄
        delta(line, INBOX)
    with with_tenant(sites.dasom), pytest.raises(NotFound):
        list_folders(line)
    box.fakes.revoke("adele")
    box.clock.advance(3600)
    with pytest.raises(NotPermitted) as caught:  # 갱신이 invalid_grant → needs_reconnect
        delta(line, INBOX)
    assert caught.value.code == "mailbox_reconnect_needed"
    before = len(box.fakes.calls)
    with pytest.raises(NotPermitted):  # 이제는 호출조차 나가지 않는다
        list_folders(line)
    assert len(box.fakes.calls) == before
    disconnect(system_principal("cli:test", "cli"), line.pk)
    with pytest.raises(NotPermitted) as gone:
        get_message(line, "x")
    assert gone.value.code == "mailbox_disconnected"


# --- 폴더 목록·메일 ---


def test_list_folders_follows_every_page(box: Mailbox) -> None:
    box.fakes.page_size = 1
    found = list_folders(box.line())
    assert [(folder.id, folder.name) for folder in found] == [
        (INBOX, "Inbox"),
        (SENT, "Sent Items"),
    ]
    assert (
        sum(request.target.startswith("/v1.0/me/mailFolders?") for request in box.fakes.calls) == 2
    )


def test_get_message_returns_head_subject_and_body(box: Mailbox) -> None:
    at = box.clock.at + timedelta(hours=1)
    provider_id = box.mail("m1", at, conversation_id="AAQk1", in_reply_to="<a1@example.com>")
    message = get_message(box.line(), provider_id)
    head = message.head
    assert (head.id, head.message_id, head.conversation_id) == (
        provider_id,
        "<m1@example.com>",
        "AAQk1",
    )
    assert (head.sender, head.to, head.in_reply_to) == (
        "adele.vance@example.com",
        ("kim@example.com",),
        "<a1@example.com>",
    )
    assert head.received_at == at
    assert (message.subject, message.body_type, message.body) == (
        "RE: 상담 일정",
        "text",
        "안녕하세요",
    )
    box.fakes.tamper["read_status"] = 404
    with pytest.raises(Rejected) as missing:  # 없는 메일은 4xx — 상태 그대로
        get_message(box.line(), provider_id)
    assert missing.value.code == "mailbox_bad_request"
    assert box.line().status == "connected"


# --- delta: 첫 시작·최소 한 번 ---


def test_first_delta_starts_at_the_first_call_and_returns_heads_only(box: Mailbox) -> None:
    start = box.clock.at
    box.mail("old", start - timedelta(hours=1))  # 첫 호출 전에 온 메일은 받지 않는다
    box.clock.advance(60)
    box.mail("new", start + timedelta(seconds=30), in_reply_to=None)
    removed = box.mail("gone", start + timedelta(seconds=40))
    box.fakes.remove_mail("adele", INBOX, removed)
    page = delta(box.line(), INBOX, since=start)
    assert ids(page.items) == ["<new@example.com>", "<gone@example.com>"]
    assert page.truncated is False
    (head, _) = page.items
    assert (head.in_reply_to, head.sender) == ("", "adele.vance@example.com")
    assert delta_filters(box.fakes) == ["receivedDateTime ge 2026-01-01T00:00:00Z"]
    (_, query) = box.fakes.delta_log[0]
    assert "body" not in query["$select"]  # 머리만 — `removed` 줄은 건너뛴다
    assert box.cursors() == {}  # 시작점은 ack 가 쓴다


def test_the_default_start_is_the_first_call_time_and_it_is_remembered(box: Mailbox) -> None:
    first = box.clock.at
    assert delta(box.line(), INBOX).items == ()
    assert box.cursors() == {INBOX: {"since": first.isoformat()}}
    box.clock.advance(3600)
    box.mail("between", first + timedelta(minutes=5))  # 첫 호출 뒤·둘째 호출 앞에 온 메일
    page = delta(box.line(), INBOX)  # ack 없이 다시 — 첫 호출 시각부터라 잃지 않는다
    assert ids(page.items) == ["<between@example.com>"]
    assert delta_filters(box.fakes) == ["receivedDateTime ge 2026-01-01T00:00:00Z"] * 2


def test_without_ack_the_same_mail_comes_again_and_ack_moves_the_start(box: Mailbox) -> None:
    start = box.clock.at
    box.mail("a", start + timedelta(minutes=1))
    first = delta(box.line(), INBOX, since=start)
    box.clock.advance(600)
    box.mail("b", start + timedelta(minutes=5))
    again = delta(box.line(), INBOX, since=start)  # 앱이 처리하다 죽었다 — ack 없음
    assert ids(first.items) == ["<a@example.com>"]
    assert ids(again.items) == ["<a@example.com>", "<b@example.com>"]
    ack_delta(box.line(), INBOX, again.cursor)
    entry = box.cursors()[INBOX]
    assert entry["ok_at"] == (start + timedelta(seconds=600)).isoformat()
    assert entry["link"].startswith("https://graph.fake-microsoft.example/")
    box.clock.advance(600)
    box.mail("c", start + timedelta(minutes=15))
    nxt = delta(box.line(), INBOX, since=start)  # 시작점이 있으면 since 는 쓰지 않는다
    assert ids(nxt.items) == ["<c@example.com>"]
    assert delta_filters(box.fakes)[-1] is None  # deltaLink 를 따라간다
    ack_delta(box.line(), INBOX, nxt.cursor)
    assert delta(box.line(), INBOX).items == ()


def test_every_page_comes_in_one_delta_and_a_failure_midway_loses_nothing(box: Mailbox) -> None:
    start = box.clock.at
    box.fakes.page_size = 2
    for number in range(5):
        box.mail(f"m{number}", start + timedelta(minutes=number))
    box.fakes.tamper["read_status"] = [None, 503]  # 둘째 쪽에서 실패
    with pytest.raises(Transient):
        delta(box.line(), INBOX, since=start)
    assert box.cursors() == {}
    page = delta(box.line(), INBOX, since=start)
    assert ids(page.items) == [f"<m{number}@example.com>" for number in range(5)]
    assert len(box.fakes.delta_log) == 4  # 실패 전 한 쪽 + 다시 받은 세 쪽
    ack_delta(box.line(), INBOX, page.cursor)
    assert delta(box.line(), INBOX).items == ()


def test_a_gap_over_the_page_cap_arrives_over_several_calls_without_loss(
    box: Mailbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    start = box.clock.at
    box.fakes.page_size = 2
    monkeypatch.setattr("sandcorp_kit.mailbox.service._MAX_PAGES", 2)
    for number in range(9):  # 쪽 5 개 — 한 호출은 두 쪽까지
        box.mail(f"m{number}", start + timedelta(minutes=number))
    seen: list[str] = []
    more: list[bool] = []
    for _ in range(5):
        page = delta(box.line(), INBOX, since=start)
        seen += ids(page.items)
        more.append(page.more)
        ack_delta(box.line(), INBOX, page.cursor)
        if not page.more:
            break
        box.clock.advance(60)
    assert seen == [f"<m{number}@example.com>" for number in range(9)]
    assert more == [True, True, False]
    assert delta(box.line(), INBOX).items == ()


def test_a_partial_ack_does_not_move_ok_at_and_a_410_midway_refills_from_it(
    box: Mailbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    start = box.clock.at
    box.fakes.page_size = 2
    monkeypatch.setattr("sandcorp_kit.mailbox.service._MAX_PAGES", 1)
    for number in range(4):
        box.mail(f"m{number}", start + timedelta(minutes=number))
    first = delta(box.line(), INBOX, since=start)
    assert first.more is True
    ack_delta(box.line(), INBOX, first.cursor)
    held = box.cursors()[INBOX]
    assert held["ok_at"] == start.isoformat()  # 끝나지 않은 묶음 — 아래 경계 그대로
    box.fakes.expire_delta("adele", INBOX)
    box.clock.advance(3600)
    page = delta(box.line(), INBOX)
    assert page.truncated is False
    assert ids(page.items)[:2] == ["<m0@example.com>", "<m1@example.com>"]  # 앞쪽부터 다시 메운다


def test_a_bundle_over_several_calls_stamps_ok_at_with_its_first_call_not_the_last(
    box: Mailbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    """more → … → done 뒤 410 이면 묶음을 연 첫 호출 시각부터 메운다 — 그 사이 메일이 다시 온다."""
    start = box.clock.at
    box.fakes.page_size = 2
    monkeypatch.setattr("sandcorp_kit.mailbox.service._MAX_PAGES", 1)
    for number in range(4):
        box.mail(f"m{number}", start + timedelta(minutes=number))
    calls = 0
    while True:
        page = delta(box.line(), INBOX, since=start)
        ack_delta(box.line(), INBOX, page.cursor)
        calls += 1
        if not page.more:
            break
        box.clock.advance(600)
        if calls == 1:  # 첫 호출과 마지막 호출 사이에 온 메일 — 이어받기가 이미 받았다고 칠 수 있다
            box.mail("between", start + timedelta(minutes=5))
    assert calls == 3
    held = box.cursors()[INBOX]
    assert held["ok_at"] == start.isoformat()  # 마지막 호출 시각(start+1200)이 아니다
    assert "open_at" not in held  # 끝난 묶음은 열린 시각을 따로 두지 않는다
    box.fakes.expire_delta("adele", INBOX)
    box.clock.advance(60)
    refill: list[str] = []
    again = delta(box.line(), INBOX)
    assert delta_filters(box.fakes)[-1] == "receivedDateTime ge 2026-01-01T00:00:00Z"
    while True:  # 메우기도 쪽 상한 때문에 여러 호출이다
        refill += ids(again.items)
        if not again.more:
            break
        ack_delta(box.line(), INBOX, again.cursor)
        again = delta(box.line(), INBOX)
    assert "<between@example.com>" in refill


def test_a_single_call_bundle_after_a_long_one_moves_ok_at_to_its_own_call(
    box: Mailbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    start = box.clock.at
    box.fakes.page_size = 2
    monkeypatch.setattr("sandcorp_kit.mailbox.service._MAX_PAGES", 1)
    for number in range(3):
        box.mail(f"m{number}", start + timedelta(minutes=number))
    while True:
        page = delta(box.line(), INBOX, since=start)
        ack_delta(box.line(), INBOX, page.cursor)
        box.clock.advance(60)
        if not page.more:
            break
    later = box.clock.at
    ack_delta(box.line(), INBOX, delta(box.line(), INBOX).cursor)  # 새 묶음 — 한 호출로 끝난다
    assert box.cursors()[INBOX]["ok_at"] == later.isoformat()


def test_folders_keep_their_own_start_points(box: Mailbox) -> None:
    start = box.clock.at
    box.mail("in", start + timedelta(minutes=1))
    box.mail("out", start + timedelta(minutes=2), SENT)
    inbox = delta(box.line(), INBOX, since=start)
    sent = delta(box.line(), SENT, since=start)
    ack_delta(box.line(), INBOX, inbox.cursor)
    ack_delta(box.line(), SENT, sent.cursor)
    assert set(box.cursors()) == {INBOX, SENT}
    box.mail("in2", start + timedelta(minutes=3))
    assert ids(delta(box.line(), INBOX).items) == ["<in2@example.com>"]
    assert delta(box.line(), SENT).items == ()


# --- delta: 시작점 만료·끊긴 기간 ---


def test_an_expired_start_point_refills_the_last_seven_days_and_says_truncated(
    box: Mailbox,
) -> None:
    start = box.clock.at
    ack_delta(box.line(), INBOX, delta(box.line(), INBOX, since=start).cursor)
    box.clock.advance(8 * 86400)  # 8일 끊김
    box.fakes.expire_delta("adele", INBOX)
    box.mail("lost", start + timedelta(hours=1))  # 7일보다 오래 전 — 받을 수 없다
    box.mail("kept", start + timedelta(days=2))
    page = delta(box.line(), INBOX)
    assert ids(page.items) == ["<kept@example.com>"]
    assert page.truncated is True
    assert delta_filters(box.fakes)[-1] == "receivedDateTime ge 2026-01-02T00:00:00Z"
    ack_delta(box.line(), INBOX, page.cursor)
    nothing = delta(box.line(), INBOX)  # 새 시작점으로 다시 이어진다
    assert (nothing.items, nothing.truncated) == ((), False)


def test_a_short_gap_refills_from_the_last_success_without_truncating(box: Mailbox) -> None:
    start = box.clock.at
    ack_delta(box.line(), INBOX, delta(box.line(), INBOX, since=start).cursor)
    box.clock.advance(5 * 86400)
    box.fakes.expire_delta("adele", INBOX)
    box.mail("before", start - timedelta(hours=1))
    box.mail("during", start + timedelta(days=1))
    page = delta(box.line(), INBOX)
    assert (ids(page.items), page.truncated) == (["<during@example.com>"], False)
    assert delta_filters(box.fakes)[-1] == "receivedDateTime ge 2026-01-01T00:00:00Z"


def test_the_gap_length_is_the_gap_days_setting(box: Mailbox) -> None:
    start = box.clock.at
    ack_delta(box.line(), INBOX, delta(box.line(), INBOX, since=start).cursor)
    box.clock.advance(3 * 86400)
    box.fakes.expire_delta("adele", INBOX)
    assert conf.gap_days() == 7
    section = {**conf.section(), "GAP_DAYS": 2}
    with mock.patch.object(conf, "section", return_value=section):
        page = delta(box.line(), INBOX)
    assert page.truncated is True  # 3일 끊김 > 2일


def test_a_rejected_fresh_delta_is_not_mistaken_for_an_expired_start(box: Mailbox) -> None:
    box.fakes.tamper["read_status"] = 410
    with pytest.raises(Rejected) as caught:
        delta(box.line(), INBOX, since=box.clock.at)
    assert caught.value.code == "mailbox_bad_request"
    assert box.cursors() == {}


def test_a_stored_start_point_pointing_elsewhere_is_never_followed(box: Mailbox) -> None:
    start = box.clock.at
    ack_delta(box.line(), INBOX, delta(box.line(), INBOX, since=start).cursor)
    row = MailConnection._base_manager.get()
    for evil in (
        "https://evil.example/v1.0/me/mailFolders/x/messages/delta?$deltatoken=1",
        "https://graph.fake-microsoft.example/v1.0/me/messages/x",
    ):
        row.cursors = {INBOX: {"link": evil, "ok_at": start.isoformat()}}
        row.save(update_fields=["cursors"])
        calls = len(box.fakes.calls)
        with pytest.raises(Rejected):
            delta(box.line(), INBOX)
        assert len(box.fakes.calls) == calls  # 토큰이 어디로도 나가지 않았다


# --- ack_delta ---


def test_ack_refuses_a_bad_cursor_and_never_goes_back(box: Mailbox) -> None:
    start = box.clock.at
    old = delta(box.line(), INBOX, since=start)
    box.clock.advance(60)
    new = delta(box.line(), INBOX, since=start)
    for bad in ("", "no-bar", "yesterday|https://x", "2026-01-01T00:00:00+00:00|"):
        with pytest.raises(Rejected) as caught:
            ack_delta(box.line(), INBOX, bad)
        assert caught.value.code == "invalid_args"
    ack_delta(box.line(), INBOX, new.cursor)
    ack_delta(box.line(), INBOX, old.cursor)  # 더 낡은 ack 는 시작점을 되돌리지 않는다
    assert box.cursors()[INBOX]["ok_at"] == new.cursor.partition("|")[0]


def test_ack_is_for_this_tenants_live_lines_only(box: Mailbox, sites: Sites) -> None:
    page = delta(box.line(), INBOX, since=box.clock.at)
    line = box.line()
    with with_tenant(sites.dasom), pytest.raises(NotFound):
        ack_delta(line, INBOX, page.cursor)
    disconnect(system_principal("cli:test", "cli"), line.pk)
    with pytest.raises(NotPermitted) as caught:
        ack_delta(line, INBOX, page.cursor)
    assert caught.value.code == "mailbox_disconnected"


# --- 오류 가름 ---


def test_a_401_forces_one_refresh_and_the_same_call_goes_again(box: Mailbox) -> None:
    calls = box.fakes.token_calls
    box.fakes.tamper["read_status"] = 401
    assert [folder.id for folder in list_folders(box.line())] == [INBOX, SENT]
    assert box.fakes.token_calls == calls + 1
    assert box.line().status == "connected"


def test_a_401_after_the_forced_refresh_needs_a_reconnect(box: Mailbox) -> None:
    box.fakes.tamper["read_status"] = [401, 401]
    with pytest.raises(NotPermitted) as caught:
        delta(box.line(), INBOX, since=box.clock.at)
    assert caught.value.code == "mailbox_reconnect_needed"
    assert (box.line().status, box.line().reason) == ("needs_reconnect", "unauthorized")
    assert AuditEvent.objects.filter(action="mailbox.invalidated").count() == 1


def test_graph_403_is_forbidden_and_a_stale_scope_list_is_caught(box: Mailbox) -> None:
    box.fakes.tamper["read_status"] = 403
    with pytest.raises(NotPermitted):
        list_folders(box.line())
    assert (box.line().status, box.line().reason) == ("needs_reconnect", "forbidden")


def test_a_graph_403_of_another_code_on_a_read_is_rejected_and_keeps_the_state(
    box: Mailbox,
) -> None:
    box.fakes.tamper.update(read_status=403, graph_code="ErrorSendAsDenied")
    with pytest.raises(Rejected) as caught:
        list_folders(box.line())
    assert caught.value.code == "mailbox_bad_request"
    assert (box.line().status, box.line().reason) == ("connected", "")


def test_the_providers_own_scope_check_maps_to_forbidden_too(
    sites: Sites, fakes: FakeProviders
) -> None:
    manager = sites.staff("mailbox.manage")
    connect(manager, fakes)  # Mail.Read 를 받지 않았는데
    MailConnection._base_manager.update(
        scopes=["Mail.Send", "User.Read", "Mail.Read"]
    )  # 줄이 낡았다
    with with_tenant(sites.hanbit), pytest.raises(NotPermitted):
        list_folders(MailConnection.objects.get())
    assert MailConnection._base_manager.get().reason == "forbidden"


def test_throttling_and_outages_are_transient_and_leave_the_state(box: Mailbox) -> None:
    box.fakes.tamper.update(read_status=429, retry_after=30)
    with pytest.raises(Transient) as slow:
        list_folders(box.line())
    assert slow.value.retry_after == 30
    box.fakes.tamper["network_down"] = True
    with pytest.raises(Transient):
        delta(box.line(), INBOX, since=box.clock.at)
    box.fakes.tamper["read_fail"] = True  # 읽기는 보냈는지 몰라도 다시 해도 된다
    with pytest.raises(Transient):
        list_folders(box.line())
    box.fakes.tamper["read_status"] = 400
    with pytest.raises(Rejected) as bad:
        list_folders(box.line())
    assert bad.value.code == "mailbox_bad_request"
    assert box.line().status == "connected"


def test_reads_leave_no_token_in_logs_audit_or_errors(
    box: Mailbox, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    line = box.line()
    secrets = (line.access_token, line.refresh_token)
    box.fakes.tamper["read_status"] = 503
    with pytest.raises(Transient) as caught:
        delta(line, INBOX, since=box.clock.at)
    ack_delta(line, INBOX, delta(line, INBOX, since=box.clock.at).cursor)
    shown = repr(caught.value) + str(caught.value) + caplog.text
    shown += "".join(str(event.meta) + str(event.changes) for event in AuditEvent.objects.all())
    shown += repr(line) + repr(delta(line, INBOX)) + str(box.cursors())
    assert not any(token in shown for token in secrets)


# --- 관리 명령 poll ---


def run(*args: str) -> str:
    out = StringIO()
    call_command("kit_mailbox", *args, stdout=out)
    return out.getvalue()


def test_poll_prints_heads_and_only_acks_when_asked(box: Mailbox) -> None:
    start = box.clock.at
    box.clock.advance(10)
    delta(box.line(), INBOX)  # 시작 시각을 적어 둔다
    provider_id = box.mail("p1", start + timedelta(seconds=15))
    first = run("poll", box.line_id, INBOX, "--tenant", "hanbit").splitlines()
    assert first == [
        f"{provider_id} <p1@example.com> 2026-01-01T00:00:15+00:00 adele.vance@example.com",
        "1 items truncated=false",
    ]
    assert box.cursors()[INBOX].keys() == {"since"}
    again = run("poll", box.line_id, INBOX, "--tenant", "hanbit", "--ack").splitlines()
    assert again[0] == first[0] and again[-1] == "acked"
    assert box.cursors()[INBOX].keys() == {"link", "ok_at"}
    assert run("poll", box.line_id, INBOX, "--tenant", "hanbit") == "0 items truncated=false\n"


def test_poll_is_for_the_named_tenants_readable_lines_only(box: Mailbox, sites: Sites) -> None:
    with pytest.raises(CommandError, match="not_found"):
        run("poll", box.line_id, INBOX, "--tenant", "dasom")
    with pytest.raises(CommandError, match="--tenant"):
        run("poll", box.line_id, INBOX)
    MailConnection._base_manager.update(scopes=["Mail.Send", "User.Read"])
    with pytest.raises(CommandError, match="mailbox_no_read"):
        run("poll", box.line_id, INBOX, "--tenant", "hanbit")
