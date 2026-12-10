"""토큰 무효·앱 제거·다시 연결(H05) — `mark_invalid`·`reconnect`·Events 입구.

입구마다 본다: `SlackClient`(Outbox `post`·`draw`, interactivity 처리기, HTTP 채널 목록), Events
(서명·`team_id`·재전송), OAuth 콜백(재설치 → 연결됨). fake 어댑터만, 시각은 `FixedClock`.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest
from django.test import Client

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.core import worker
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import NotFound, NotPermitted, Transient
from sandcorp_kit.core.models import Outbox, Tenant
from sandcorp_kit.core.principal import SESSION_ISSUER, Principal
from sandcorp_kit.slack import fake, posting, service
from sandcorp_kit.slack.client import SlackClient
from sandcorp_kit.slack.models import SlackCard, SlackInstallation
from sandcorp_kit.slack.states import INSTALLATIONS
from tests.slack_helpers import (
    DISCONNECT,
    NOW,
    TEAM,
    TOKEN,
    TS,
    Recorder,
    Workspace,
    block_actions,
    callback,
    connect,
    event_body,
    form_body,
    manager,
    post,
    post_events,
    signed,
    start_install,
    tenant_header,
)
from tests.vectors import load

pytestmark = pytest.mark.django_db

NEW_TOKEN = "xoxb-new-granted-token"
CHANNELS = "/kit/slack/channels/"


def _row(space: Workspace) -> SlackInstallation:
    return SlackInstallation.objects.get(pk=space.installation.pk)


def _status(space: Workspace) -> tuple[str, str]:
    row = _row(space)
    return row.status, row.reconnect_reason


def _audit(action: str) -> list[AuditEvent]:
    return list(AuditEvent.objects.filter(action=action))


def _security(action: str) -> list[object]:
    return [e.meta["reason"] for e in AuditEvent.objects.filter(action=action)]


def _principal(tenant: Tenant, *scopes: str) -> Principal:
    return Principal(
        iss=SESSION_ISSUER,
        sub="9",
        kind="user",
        via="web",
        user_id="9",
        tenant_id=tenant.pk,
        scopes=frozenset(scopes),
    )


def _revoke() -> None:
    fake.revoke(TOKEN)


def _event(space: Workspace, body: bytes, headers: dict[str, str] | None = None) -> Any:
    return post_events(body, {**signed(body), **(headers or {})})


# --- 전이표 ---


def test_the_transition_table_matches_the_vector() -> None:
    assert INSTALLATIONS.as_table() == load("slack/transitions.json")


def test_mark_invalid_and_reconnect_follow_the_table(space: Workspace) -> None:
    row = space.installation
    assert service.mark_invalid(row, "invalid_auth") is True
    assert _status(space) == ("needs_reconnect", "invalid_auth")
    assert _row(space).reconnect_needed_at == NOW
    assert service.mark_invalid(row, "invalid_auth") is False  # 이미 무효 — 0행
    assert len(_audit("slack.invalidated")) == 1
    with pytest.raises(Exception, match="reconnect"):  # connected 가 아니면 reconnect 가 없다
        INSTALLATIONS.transition_or_raise(SlackInstallation.objects, row.pk, "mark_invalid")
    service.store_installation(space.tenant, team_id=TEAM, bot_token=NEW_TOKEN)
    assert _status(space) == ("connected", "")
    assert _row(space).reconnect_needed_at is None
    assert service.mark_invalid(row, "invalid_auth") is True  # 다시 연결한 뒤 새 무효는 새 이긴 쪽


def test_a_late_call_with_the_old_token_does_not_invalidate_the_new_connection(
    space: Workspace,
) -> None:
    """재연결 직후 늦게 끝난 옛 토큰 호출의 invalid_auth 는 새 판의 연결을 건드리지 않는다."""
    old = SlackInstallation.objects.get(pk=space.installation.pk)  # 옛 판(installed_at=NOW)
    service.mark_invalid(space.installation, "app_uninstalled")
    with use_clock(FixedClock(NOW.replace(hour=13))):
        service.store_installation(space.tenant, team_id=TEAM, bot_token=NEW_TOKEN)
        assert _status(space) == ("connected", "")
        _revoke()  # 옛 토큰은 이제 Slack 이 무효라 한다
        with pytest.raises(NotPermitted):
            SlackClient(old).users_info("U0001")
    assert _status(space) == ("connected", "")
    assert len(_audit("slack.invalidated")) == 1  # 처음 한 번뿐


# --- SlackClient: 모든 메서드가 같은 길 ---

_CALLS: dict[str, Callable[[SlackClient], object]] = {
    "post_message": lambda c: c.post_message("C0001", "글"),
    "update_message": lambda c: c.update_message("C0001", "1.1", "글"),
    "post_ephemeral": lambda c: c.post_ephemeral("C0001", "U0001", "글"),
    "users_info": lambda c: c.users_info("U0001"),
    "bot_channels": lambda c: c.bot_channels(),
}


@pytest.mark.parametrize("method", sorted(_CALLS))
def test_invalid_auth_marks_the_installation_once_and_is_raised(
    space: Workspace, method: str
) -> None:
    _revoke()
    client = SlackClient(space.installation)
    with pytest.raises(NotPermitted) as caught:
        _CALLS[method](client)
    assert caught.value.code == "slack_auth_invalid"
    assert _status(space) == ("needs_reconnect", "invalid_auth")
    assert space.installation.status == "needs_reconnect"  # 메모리의 줄도 같다
    with pytest.raises(NotPermitted):  # 두 번째 호출도 같은 오류, 표시는 그대로 한 번
        _CALLS[method](client)
    assert len(_audit("slack.invalidated")) == 1


@pytest.mark.parametrize(
    "failure",
    [Transient("ratelimited"), NotFound("x")],
    ids=["ratelimited", "not_found"],
)
def test_other_errors_do_not_mark_the_installation(space: Workspace, failure: Exception) -> None:
    space.fake.fail.append(failure)
    with pytest.raises(type(failure)):
        SlackClient(space.installation).post_message("C0001", "글")
    assert _status(space) == ("connected", "")


def test_a_channel_error_does_not_mark_the_installation(space: Workspace) -> None:
    with pytest.raises(Exception, match="channel_not_found"):
        SlackClient(space.installation).post_message("C9999", "글")
    assert _status(space) == ("connected", "")


# --- Outbox: 한 번에 멈추고 이후는 dead ---


def test_one_invalid_auth_stops_the_rest_and_keeps_the_card_settings(
    space: Workspace, recorder: Recorder
) -> None:
    with with_tenant(space.tenant):
        first = posting.post_card(_principal(space.tenant), "demo", "order-2", "C0001")
        second = posting.post_card(_principal(space.tenant), "demo", "order-3", "C0001")
    _revoke()
    assert worker.run_once("w").dead == 2  # 첫 줄은 invalid_auth, 둘째는 Slack 을 부르지 않고
    assert _status(space) == ("needs_reconnect", "invalid_auth")
    errors = [r.last_error for r in Outbox.objects.filter(topic="slack.card.post")]
    assert sorted("invalid_auth" in e for e in errors) == [False, True]  # 한 줄만 Slack 에 부딪혔다
    assert sorted("끊겼다" in e for e in errors) == [False, True]
    assert len(_audit("slack.invalidated")) == 1
    with with_tenant(space.tenant):  # 카드 줄·채널·설치 줄은 그대로
        kept = {c.pk: (c.channel, c.ts, c.installation_id) for c in SlackCard.objects.all()}
    assert kept[first.pk] == ("C0001", None, space.installation.pk)
    assert kept[second.pk] == ("C0001", None, space.installation.pk)
    assert kept[space.card.pk][2] == space.installation.pk
    assert _row(space).live_team_id == TEAM and _row(space).secret == TOKEN


def test_the_draw_row_marks_too_and_new_work_is_refused(
    space: Workspace, recorder: Recorder
) -> None:
    with with_tenant(space.tenant):
        assert posting.redraw("demo", "order-1") == 1
    _revoke()
    assert worker.run_once("w").dead == 1
    assert _status(space) == ("needs_reconnect", "invalid_auth")
    with with_tenant(space.tenant):
        for call in (
            lambda: posting.post_card(_principal(space.tenant), "demo", "o", "C0001"),
            lambda: posting.redraw("demo", "order-1"),
            lambda: posting.refresh_channels(_principal(space.tenant, "slack.read")),
        ):
            with pytest.raises(NotFound) as caught:
                call()
            assert caught.value.code == "slack_not_connected"


# --- interactivity ---


def test_a_click_after_invalidation_does_nothing(space: Workspace, recorder: Recorder) -> None:
    service.mark_invalid(space.installation, "invalid_auth")
    body = form_body(block_actions())
    assert post(body, signed(body)).status_code == 200
    assert not Outbox.objects.filter(topic="slack.interaction").exists()
    assert _security("slack.unknown_team") == ["no_installation"]
    assert recorder.actions == []


def test_a_queued_click_dies_when_the_installation_went_invalid(
    space: Workspace, recorder: Recorder
) -> None:
    body = form_body(block_actions())
    assert post(body, signed(body)).status_code == 200
    service.mark_invalid(space.installation, "invalid_auth")
    assert worker.run_once("w").dead == 1
    assert recorder.actions == []


def test_a_queued_click_with_a_revoked_token_marks_at_the_link_step(
    space: Workspace, recorder: Recorder
) -> None:
    body = form_body(block_actions())
    assert post(body, signed(body)).status_code == 200
    _revoke()
    assert worker.run_once("w").dead == 1  # 사람 잇기의 `users.info` 가 먼저 부딪힌다
    assert _status(space) == ("needs_reconnect", "invalid_auth")
    assert recorder.actions == [] and _security("slack.link_denied") == []


def test_an_app_handler_hitting_invalid_auth_still_marks_the_installation(
    space: Workspace, recorder: Recorder
) -> None:
    def handle(ctx: Any) -> str:
        recorder.actions.append(ctx)
        _revoke()  # 사람 잇기(`users.info`)는 지났고, 처리기가 부를 때 토큰이 무효가 된다
        SlackClient(space.installation).post_message("C0001", "처리기가 부른다")
        return "approved"

    with fake_kind(recorder, handle):
        body = form_body(block_actions())
        assert post(body, signed(body)).status_code == 200
        assert worker.run_once("w").done == 1  # 재시도하지 않는다(처리기가 두 번 불리지 않게)
    assert len(recorder.actions) == 1
    assert _status(space) == ("needs_reconnect", "invalid_auth")
    assert _audit("slack.action") == [] and space.fake.ephemerals == []


class fake_kind:
    """`demo` 카드 종류의 처리기만 바꿔 끼운다."""

    def __init__(self, recorder: Recorder, handle: Callable[[Any], str]) -> None:
        from sandcorp_kit.slack.cards import CARD_KINDS, CardKind

        self._manager = CARD_KINDS.override(
            {"demo": CardKind("demo", "demo", handle, recorder.render)}
        )

    def __enter__(self) -> None:
        self._manager.__enter__()

    def __exit__(self, *exc: object) -> None:
        self._manager.__exit__(*exc)


# --- HTTP 채널 목록 ---


def test_the_channel_list_marks_on_invalid_auth_then_says_not_connected(
    space: Workspace,
) -> None:
    client = manager(space.tenant, "r", "slack.read")
    _revoke()
    reply = client.get(CHANNELS, headers=tenant_header(space.tenant))
    assert (reply.status_code, reply.json()["error"]) == (403, "slack_auth_invalid")
    assert _status(space) == ("needs_reconnect", "invalid_auth")  # 요청이 롤백돼도 남는다
    again = client.get(CHANNELS, headers=tenant_header(space.tenant))
    assert (again.status_code, again.json()["error"]) == (404, "slack_not_connected")


# --- Events 입구: 서명·url_verification ---


def test_url_verification_gives_the_challenge_back(space: Workspace) -> None:
    body = (
        b'{"token": "t", "type": "url_verification",'
        b' "challenge": "3eZbrw1aBm2rZgRNFdxV2595E9CY3gmdALWMmHkvFXO7tYXAYM8P"}'
    )
    reply = _event(space, body)
    assert reply.status_code == 200 and reply["Content-Type"].startswith("text/plain")
    assert reply.content == b"3eZbrw1aBm2rZgRNFdxV2595E9CY3gmdALWMmHkvFXO7tYXAYM8P"
    assert _status(space) == ("connected", "")


def test_url_verification_is_signed_like_everything_else(space: Workspace) -> None:
    body = b'{"challenge": "abc", "type": "url_verification"}'
    reply = post_events(body, signed(body, secret="another-secret-0000"))
    assert (reply.status_code, reply.json()["error"]) == (401, "invalid_signature")
    assert b"abc" not in reply.content


def test_a_missing_or_malformed_header_and_a_stale_clock_are_refused(space: Workspace) -> None:
    body = event_body()
    assert post_events(body, {}).status_code == 400
    assert post_events(body, signed(body, signature="v0=zz")).status_code == 400
    assert post_events(body, signed(body, ts=str(int(TS) - 301))).status_code == 401
    assert post_events(body, signed(body, ts=str(int(TS) - 299))).status_code == 200
    assert sorted(map(str, _security("slack.signature"))) == [
        "expired",
        "malformed_header",
        "missing_header",
    ]


def test_a_signed_garbage_body_is_a_bad_request(space: Workspace) -> None:
    for body in (
        b"{nope",
        b"[]",
        b'{"type": "event_callback", "event": {"type": "app_uninstalled"}}',
    ):
        reply = _event(space, body)
        assert (reply.status_code, reply.json()["error"]) == (400, "invalid_args")
    assert _status(space) == ("connected", "")


def test_a_body_over_one_megabyte_is_refused(space: Workspace) -> None:
    body = b"{" + b" " * (1024 * 1024 + 1) + b"}"
    assert _event(space, body).status_code == 400


# --- Events 입구: 사건 → mark_invalid ---


EVENTS_VECTOR = load("slack/events.json")


@pytest.mark.parametrize("case", EVENTS_VECTOR["cases"], ids=lambda case: case["name"])
def test_events_vector(space: Workspace, case: dict[str, Any]) -> None:
    body = event_body(
        case["event"],
        team=case["team"],
        event_time=int(NOW.timestamp()) + case["event_time_offset"],
    )
    for _ in range(case["repeat"]):  # Slack 재전송 — 서명도 같다
        reply = _event(space, body)
        assert reply.status_code == 200 and reply.content == b""
    expect = case["expect"]
    assert _status(space) == (expect["status"], expect["reason"])
    assert len(_audit("slack.invalidated")) == expect["invalidated"]
    seen = [
        [e.action, e.meta["reason"]]
        for e in AuditEvent.objects.filter(action__in=["slack.stale_event", "slack.unknown_team"])
    ]
    assert seen == expect["security"]
    if expect["invalidated"]:
        (audit,) = _audit("slack.invalidated")
        assert (audit.tenant_id, audit.meta["reason"]) == (space.tenant.pk, expect["reason"])
        assert audit.actor_kind == "anonymous"  # 서명이 인증이라 로그인한 사람이 없다
        assert TOKEN not in str(audit.meta)


def test_a_retransmitted_event_is_heard_once(space: Workspace) -> None:
    body = event_body()
    for _ in range(3):  # Slack 재전송 — 서명도 같다
        assert _event(space, body).status_code == 200
    assert len(_audit("slack.invalidated")) == 1
    assert _row(space).reconnect_needed_at == NOW
    other = event_body({"type": "tokens_revoked", "tokens": {"bot": ["U0BOT"]}})
    assert _event(space, other).status_code == 200  # 이미 무효인 줄은 까닭도 바뀌지 않는다
    assert _status(space) == ("needs_reconnect", "app_uninstalled")
    assert len(_audit("slack.invalidated")) == 1


def test_an_unknown_team_is_dropped_with_a_security_record(space: Workspace, dasom: Tenant) -> None:
    other = connect(dasom, team="T0002", token="xoxb-fake-token-2")
    assert _event(space, event_body(team="T9999")).status_code == 200
    assert _security("slack.unknown_team") == ["no_installation"]
    assert _status(space) == ("connected", "")
    assert SlackInstallation.objects.get(pk=other.installation.pk).status == "connected"


def test_the_team_in_the_signed_body_decides_the_tenant_not_the_header(
    space: Workspace, dasom: Tenant
) -> None:
    other = connect(dasom, team="T0002", token="xoxb-fake-token-2")
    body = event_body(team="T0002")
    assert _event(space, body, {"X-Tenant": space.tenant.slug}).status_code == 200  # 위조
    assert _status(space) == ("connected", "")
    assert SlackInstallation.objects.get(pk=other.installation.pk).status == "needs_reconnect"


def test_an_event_for_a_disconnected_team_finds_no_installation(space: Workspace) -> None:
    client = manager(space.tenant)
    assert client.post(DISCONNECT, headers=tenant_header(space.tenant)).status_code == 200
    assert _event(space, event_body()).status_code == 200
    assert _security("slack.unknown_team") == ["no_installation"]
    assert _row(space).status == "disconnected"


def test_a_late_old_event_does_not_invalidate_a_fresh_connection(space: Workspace) -> None:
    old = int(NOW.timestamp()) - 60  # 설치(`installed_at`=NOW)보다 앞선 사건
    assert _event(space, event_body(event_time=old)).status_code == 200
    assert _status(space) == ("connected", "")
    assert _security("slack.stale_event") == ["before_install"]
    assert _event(space, event_body(event_time=int(NOW.timestamp()))).status_code == 200
    assert _status(space) == ("needs_reconnect", "app_uninstalled")


def test_an_event_in_the_same_second_as_a_fractional_install_time_is_not_stale(
    space: Workspace,
) -> None:
    """`event_time` 은 정수 초라 설치 직후(소수 초)의 같은 초 사건을 옛것으로 버리면 안 된다."""
    SlackInstallation.objects.filter(pk=space.installation.pk).update(
        installed_at=NOW + timedelta(milliseconds=700)
    )
    assert _event(space, event_body(event_time=int(NOW.timestamp()))).status_code == 200
    assert _status(space) == ("needs_reconnect", "app_uninstalled")
    assert _security("slack.stale_event") == []


# --- 다시 연결 ---


def _reinstall(
    client: Client, tenant: Tenant, code: str, team: str = TEAM, *, same: Workspace | None = None
) -> dict[str, str]:
    granted = fake.grant(code, team, bot_token=NEW_TOKEN)
    if same is not None:  # 같은 Slack 작업 공간이 새 토큰으로 열린다(글·ts 가 이어진다)
        fake.WORKSPACES[NEW_TOKEN] = same.fake
    else:
        assert granted
    state = start_install(client, tenant)
    status, query = callback(client, code=code, state=state)
    assert status == 302
    return query


def test_the_same_tenant_reinstalling_reconnects_the_same_row(
    space: Workspace, recorder: Recorder
) -> None:
    service.mark_invalid(space.installation, "app_uninstalled")
    later = FixedClock(NOW.replace(hour=13))
    with use_clock(later):
        assert _reinstall(manager(space.tenant), space.tenant, "c1", same=space) == {
            "slack": "connected"
        }
    row = _row(space)
    assert (row.status, row.reconnect_reason, row.reconnect_needed_at) == ("connected", "", None)
    assert row.secret == NEW_TOKEN and row.installed_at == later.now()
    assert SlackInstallation.objects.count() == 1  # 새 줄이 아니다
    with with_tenant(space.tenant):
        assert SlackCard.objects.get(pk=space.card.pk).installation_id == row.pk
    assert len(_audit("slack.reconnected")) == 1 and len(_audit("slack.installed")) == 1
    assert NEW_TOKEN not in str([e.meta for e in AuditEvent.objects.all()])
    # 다시 연결하니 보내기가 풀린다.
    with with_tenant(space.tenant):
        card = posting.post_card(_principal(space.tenant), "demo", "order-9", "C0001")
    assert worker.run_once("w").done == 1
    with with_tenant(space.tenant):
        assert SlackCard.objects.get(pk=card.pk).ts is not None


def test_reinstalling_another_team_while_invalid_is_already_connected(
    space: Workspace,
) -> None:
    service.mark_invalid(space.installation, "invalid_auth")
    query = _reinstall(manager(space.tenant), space.tenant, "c2", team="T0009")
    assert query == {"slack": "error", "reason": "already_connected"}
    assert _status(space) == ("needs_reconnect", "invalid_auth")


def test_another_tenant_cannot_take_an_invalid_teams_connection(
    space: Workspace, dasom: Tenant
) -> None:
    service.mark_invalid(space.installation, "invalid_auth")
    query = _reinstall(manager(dasom), dasom, "c3")
    assert query == {"slack": "error", "reason": "team_taken"}
    assert _status(space) == ("needs_reconnect", "invalid_auth")
    assert SlackInstallation.objects.count() == 1


def test_an_invalid_installation_can_be_disconnected_and_the_team_freed(
    space: Workspace, dasom: Tenant
) -> None:
    service.mark_invalid(space.installation, "invalid_auth")
    client = manager(space.tenant)
    reply = client.post(DISCONNECT, headers=tenant_header(space.tenant))
    assert reply.status_code == 200 and reply.json()["status"] == "disconnected"
    row = _row(space)
    assert (row.live_team_id, row.live_tenant_id, row.secret) == (None, None, "")
    assert _reinstall(manager(dasom), dasom, "c4") == {"slack": "connected"}  # 새 줄
