"""#351·#352·#364 — 토큰 폐기·`team.name`·끊긴 team 의 단추·카드 처리기 갈래·글 바꾸기·알림 만료.

fake 어댑터와 `FixedClock` 만 쓴다(고정 대기 없음). 실계정 동작은 spec 「실계정 미확인」.
"""

from __future__ import annotations

from datetime import timedelta
from io import StringIO
from typing import Any

import pytest
from django.core.management import call_command
from django.db import connection, transaction

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.core import worker
from sandcorp_kit.core.clock import FixedClock, clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import KitConfigError, NotPermitted, Transient
from sandcorp_kit.core.models import Outbox, Tenant
from sandcorp_kit.core.principal import SESSION_ISSUER, Principal
from sandcorp_kit.slack import conf, fake, posting, replies, response_url
from sandcorp_kit.slack.cards import CARD_KINDS, UNCHANGED, CardAction, CardKind, CardResult
from sandcorp_kit.slack.checks import check_card_expiry, check_texts
from sandcorp_kit.slack.models import SlackCard, SlackInstallation
from tests.slack_helpers import (
    DISCONNECT,
    NOW,
    RESPONSE_URL,
    TEAM,
    TOKEN,
    Recorder,
    Workspace,
    block_actions,
    callback,
    connect,
    form_body,
    manager,
    post,
    signed,
    start_install,
    tenant_header,
)

REPLY = "slack.reply"
POST = "slack.card.post"
DRAW = "slack.card.draw"


def _audit(action: str) -> list[AuditEvent]:
    return list(AuditEvent.objects.filter(action=action))


def _click(**kw: Any) -> None:
    body = form_body(block_actions(**kw))
    assert post(body, signed(body)).status_code == 200


def _installation(pk: str) -> SlackInstallation:
    return SlackInstallation.objects.get(pk=pk)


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


def _advance(seconds: float) -> None:
    now = clock()
    assert isinstance(now, FixedClock)
    now.advance(seconds)


def _settings(settings: Any, **slack: object) -> None:
    settings.SANDCORP_KIT = {
        **settings.SANDCORP_KIT,
        "SLACK": {**settings.SANDCORP_KIT["SLACK"], **slack},
    }


# --- #351-1 끊기가 커밋된 뒤 토큰 폐기 ---


def _revoked() -> list[AuditEvent]:
    return _audit("slack.token_revoked")


def test_disconnect_revokes_the_token_at_slack_after_the_commit(
    hanbit: Tenant, recorder: Recorder, django_capture_on_commit_callbacks: Any
) -> None:
    space = connect(hanbit)
    with django_capture_on_commit_callbacks(execute=True) as callbacks:
        answer = manager(hanbit).post(DISCONNECT, headers=tenant_header(hanbit))
    assert answer.status_code == 200 and len(callbacks) == 1
    assert ("auth.revoke", "", "") in fake.CALLS
    assert TOKEN not in fake.WORKSPACES  # Slack 쪽에서도 더는 통하지 않는다
    row = _installation(space.installation.pk)
    assert (row.status, row.secret) == ("disconnected", "")  # 줄의 토큰은 이미 비었다
    (event,) = _audit("slack.disconnected")
    assert event.meta["revoke"] == "scheduled"
    (done,) = _revoked()
    assert done.meta["revoke"] == "ok" and "revoke_error" not in done.meta
    assert done.tenant_id == hanbit.pk and done.target_id == space.installation.pk


@pytest.mark.parametrize(
    ("error", "code"),
    [(Transient("ratelimited"), "transient"), (NotPermitted("invalid_auth"), "forbidden")],
    ids=["transient", "already_invalid"],
)
def test_a_failed_revoke_does_not_stop_the_disconnect_and_is_recorded(
    hanbit: Tenant,
    recorder: Recorder,
    error: Exception,
    code: str,
    django_capture_on_commit_callbacks: Any,
) -> None:
    space = connect(hanbit)
    space.fake.fail.append(error)
    with django_capture_on_commit_callbacks(execute=True):
        answer = manager(hanbit).post(DISCONNECT, headers=tenant_header(hanbit))
    assert answer.status_code == 200
    row = _installation(space.installation.pk)
    assert (row.status, row.secret) == ("disconnected", "")
    (done,) = _revoked()
    assert done.meta["revoke"] == "failed"
    assert done.meta["revoke_error"] == getattr(error, "code", code)


def test_an_adapter_without_auth_revoke_still_leaves_the_audit_with_the_class_name(
    hanbit: Tenant,
    recorder: Recorder,
    monkeypatch: pytest.MonkeyPatch,
    django_capture_on_commit_callbacks: Any,
) -> None:
    """앱이 직접 만든 어댑터에 `auth_revoke` 가 없어 `AttributeError` 가 나도 감사는 남는다."""
    from sandcorp_kit.slack import slots

    class Old:  # `auth_revoke` 가 없는 옛 어댑터
        pass

    space = connect(hanbit)
    monkeypatch.setattr(slots.api, "resolve", lambda *a, **k: Old())
    with django_capture_on_commit_callbacks(execute=True):
        assert manager(hanbit).post(DISCONNECT, headers=tenant_header(hanbit)).status_code == 200
    assert _installation(space.installation.pk).status == "disconnected"
    (done,) = _revoked()
    assert done.meta["revoke"] == "failed"
    assert done.meta["revoke_error"] == "AttributeError"
    assert TOKEN not in str(done.meta) and "auth_revoke" not in str(done.meta)


def test_a_connection_that_needs_reconnect_is_not_revoked_again(
    hanbit: Tenant, recorder: Recorder, django_capture_on_commit_callbacks: Any
) -> None:
    space = connect(hanbit)
    SlackInstallation.objects.filter(pk=space.installation.pk).update(status="needs_reconnect")
    with django_capture_on_commit_callbacks(execute=True) as callbacks:
        assert manager(hanbit).post(DISCONNECT, headers=tenant_header(hanbit)).status_code == 200
    assert callbacks == [] and not [c for c in fake.CALLS if c[0] == "auth.revoke"]
    (event,) = _audit("slack.disconnected")
    assert event.meta["revoke"] == "skipped" and _revoked() == []


def test_a_rolled_back_disconnect_never_revokes_the_token(
    space: Workspace, django_capture_on_commit_callbacks: Any
) -> None:
    """앱이 `atomic`(또는 `ATOMIC_REQUESTS`) 안에서 부르고 바깥이 롤백되면 토큰도 줄도 그대로다."""
    from sandcorp_kit.slack import service

    with (
        django_capture_on_commit_callbacks(execute=True) as callbacks,
        pytest.raises(RuntimeError),
        transaction.atomic(),
    ):
        with with_tenant(space.tenant):
            service.disconnect(_principal(space.tenant, "slack.manage"))
        raise RuntimeError("바깥 트랜잭션이 실패했다")
    assert callbacks == []  # 롤백이면 콜백은 버려진다
    assert TOKEN in fake.WORKSPACES and not [c for c in fake.CALLS if c[0] == "auth.revoke"]
    row = _installation(space.installation.pk)
    assert row.status == "connected" and row.secret == TOKEN and _revoked() == []


def test_the_service_revokes_only_after_the_outer_transaction_commits(
    space: Workspace, django_capture_on_commit_callbacks: Any
) -> None:
    from sandcorp_kit.slack import service

    with (
        django_capture_on_commit_callbacks(execute=False) as callbacks,
        transaction.atomic(),
        with_tenant(space.tenant),
    ):
        service.disconnect(_principal(space.tenant, "slack.manage"))
        assert TOKEN in fake.WORKSPACES  # 아직 바깥이 커밋되지 않았다
    assert len(callbacks) == 1 and TOKEN in fake.WORKSPACES
    callbacks[0]()  # 커밋된 뒤에야 부른다
    assert TOKEN not in fake.WORKSPACES and _revoked()[0].meta["revoke"] == "ok"


def test_the_revoked_token_is_the_one_locked_at_disconnect_not_a_swapped_one(
    hanbit: Tenant, recorder: Recorder, django_capture_on_commit_callbacks: Any
) -> None:
    space = connect(hanbit)
    client = manager(hanbit)
    fake.grant("c9", TEAM, bot_token="xoxb-fake-new-9")  # 재설치로 토큰이 바뀐다
    callback(client, code="c9", state=start_install(client, hanbit))
    with django_capture_on_commit_callbacks(execute=True):
        client.post(DISCONNECT, headers=tenant_header(hanbit))
    assert "xoxb-fake-new-9" not in fake.WORKSPACES and TOKEN in fake.WORKSPACES
    assert _installation(space.installation.pk).status == "disconnected"


def test_the_admin_action_revokes_after_commit_too(
    space: Workspace, django_capture_on_commit_callbacks: Any
) -> None:
    from sandcorp_kit.slack.admin import InstallationAdmin
    from tests.slack.test_slack_entrances import _request, _site, _staff

    boss = _staff(space.tenant, "boss", "slack.read", "slack.manage")
    rows = SlackInstallation.objects.filter(pk=space.installation.pk)
    with django_capture_on_commit_callbacks(execute=True) as callbacks, with_tenant(space.tenant):
        InstallationAdmin(SlackInstallation, _site()).disconnect_selected(
            _request(boss, method="post"), rows
        )
    assert len(callbacks) == 1 and TOKEN not in fake.WORKSPACES
    assert [e.meta["revoke"] for e in _revoked()] == ["ok"]


def test_the_management_command_revokes_after_commit_too(
    space: Workspace, django_capture_on_commit_callbacks: Any
) -> None:
    with django_capture_on_commit_callbacks(execute=True) as callbacks:
        call_command("kit_slack", "disconnect", "--tenant", space.tenant.slug, stdout=StringIO())
    assert len(callbacks) == 1 and TOKEN not in fake.WORKSPACES
    assert [e.meta["revoke"] for e in _revoked()] == ["ok"]


# --- #351-3 team.name ---


def test_the_team_name_is_stored_on_install_and_refreshed_on_reinstall(
    hanbit: Tenant, recorder: Recorder
) -> None:
    client = manager(hanbit)
    fake.grant("c1", TEAM, bot_token="xoxb-fake-new-1", team_name="한빛 학교")
    assert callback(client, code="c1", state=start_install(client, hanbit))[1] == {
        "slack": "connected"
    }
    (row,) = SlackInstallation.objects.filter(status="connected")
    assert row.team_name == "한빛 학교"
    fake.grant("c2", TEAM, bot_token="xoxb-fake-new-2", team_name="한빛 초등학교")
    callback(client, code="c2", state=start_install(client, hanbit))
    assert _installation(row.pk).team_name == "한빛 초등학교"
    fake.grant("c3", TEAM, bot_token="xoxb-fake-new-3")  # 이름을 안 주면 있던 이름을 지우지 않는다
    callback(client, code="c3", state=start_install(client, hanbit))
    assert _installation(row.pk).team_name == "한빛 초등학교"


def test_existing_rows_start_with_an_empty_team_name(space: Workspace) -> None:
    assert _installation(space.installation.pk).team_name == ""
    with connection.cursor() as cursor:
        cursor.execute("SELECT team_name FROM kit_slack_slackinstallation")
        assert cursor.fetchone() == ("",)


# --- #351-2 끊긴 team 의 단추 ---


def test_a_disconnected_teams_click_gets_an_ephemeral_reply_through_the_outbox(
    space: Workspace,
) -> None:
    from sandcorp_kit.slack import service

    with with_tenant(space.tenant):
        service.disconnect(_principal(space.tenant, "slack.manage"))
    _click(response_url=RESPONSE_URL)
    assert not Outbox.objects.filter(topic="slack.interaction").exists()
    (row,) = Outbox.objects.filter(topic=REPLY)  # 외부 효과는 줄로만 — 아직 아무것도 안 나갔다
    assert row.tenant == space.tenant and fake.RESPONSES == []
    assert [e.meta["reason"] for e in _audit("slack.unknown_team")] == ["disconnected"]
    assert worker.run_once("w").done == 1
    assert [(r.url, r.text) for r in fake.RESPONSES] == [(RESPONSE_URL, replies.DISCONNECTED)]
    _click(response_url=RESPONSE_URL)  # Slack 재전송 — 답은 한 번
    assert Outbox.objects.filter(topic=REPLY).count() == 1


@pytest.mark.parametrize("url", [None, "https://evil.example/x", "http://hooks.slack.com/x"])
def test_a_disconnected_click_without_a_usable_response_url_leaves_no_reply(
    space: Workspace, url: str | None
) -> None:
    from sandcorp_kit.slack import service

    with with_tenant(space.tenant):
        service.disconnect(_principal(space.tenant, "slack.manage"))
    _click(**({} if url is None else {"response_url": url}))
    assert not Outbox.objects.filter(topic=REPLY).exists()


def test_the_disconnected_text_can_be_changed_by_texts(space: Workspace, settings: Any) -> None:
    from sandcorp_kit.slack import service

    _settings(settings, TEXTS={"DISCONNECTED": "앱 A 와 Slack 연결이 끊겼습니다."})
    with with_tenant(space.tenant):
        service.disconnect(_principal(space.tenant, "slack.manage"))
    _click(response_url=RESPONSE_URL)
    worker.run_once("w")
    assert [r.text for r in fake.RESPONSES] == ["앱 A 와 Slack 연결이 끊겼습니다."]


def test_a_connected_click_keeps_a_valid_response_url_and_drops_a_bad_one(
    space: Workspace,
) -> None:
    _click(response_url=RESPONSE_URL)
    _click(trigger="trigger-2", response_url="https://evil.example/hook")
    first, second = Outbox.objects.filter(topic="slack.interaction").order_by("created_at")
    assert first.payload["response_url"] == RESPONSE_URL
    assert "response_url" not in second.payload


@pytest.mark.parametrize(
    ("value", "found"),
    [
        (RESPONSE_URL, False),
        ("http://hooks.slack.com/actions/T1/1/x", True),
        ("https://hooks.slack.com.evil.example/actions/T1/1/x", True),
        ("https://evil.example/hooks.slack.com/x", True),
        ("https://hooks.slack.com@evil.example/x", True),
        ("https://hooks.slack.com:8443/x", True),
        ("https://hooks.slack.com\\@evil.example/x", True),
        ("https://hooks.slack.com", True),
        ("https://hooks.slack.com/a b", True),
        ("", True),
        (None, True),
    ],
)
def test_response_url_is_restricted_to_slacks_hooks_domain(value: object, found: bool) -> None:
    assert (response_url.problem(value) is not None) is found


# --- #352-1 처리기가 본인 답을 남김 ---


def _kind(recorder: Recorder, result: Any) -> CardKind:
    def handle(ctx: CardAction) -> Any:
        recorder.actions.append(ctx)
        return result

    return CardKind("demo", "demo", handle, recorder.render)


def test_a_handler_can_reply_privately_and_still_commit_and_redraw(
    space: Workspace, recorder: Recorder
) -> None:
    with CARD_KINDS.override({"demo": _kind(recorder, CardResult("approved", "이미 처리했어요"))}):
        _click(response_url=RESPONSE_URL)
        assert worker.run_once("w").done == 1  # slack.interaction
    (event,) = _audit("slack.action")
    assert event.meta["state"] == "approved"
    (reply,) = Outbox.objects.filter(topic=REPLY)
    assert reply.payload["text"] == "이미 처리했어요"
    assert Outbox.objects.filter(topic=DRAW).count() == 1  # 거부와 달리 그리기는 남는다
    worker.run_once("w")
    worker.run_once("w")
    assert [r.text for r in fake.RESPONSES] == ["이미 처리했어요"]
    assert [c for c in fake.CALLS if c[0] == "chat.update"]


def test_the_private_reply_falls_back_to_post_ephemeral_without_a_response_url(
    space: Workspace, recorder: Recorder
) -> None:
    with CARD_KINDS.override({"demo": _kind(recorder, CardResult("approved", "안내"))}):
        _click()
        worker.run_once("w")
    worker.run_once("w")
    assert [(e.user, e.text) for e in space.fake.ephemerals] == [("U0001", "안내")]
    assert fake.RESPONSES == []


# --- #352-2 바뀐 것 없음 ---


def test_a_handler_that_reports_nothing_changed_issues_no_chat_update(
    space: Workspace, recorder: Recorder
) -> None:
    with CARD_KINDS.override({"demo": _kind(recorder, UNCHANGED)}):
        _click()
        assert worker.run_once("w").done == 1
    assert not Outbox.objects.filter(topic__in=[DRAW, REPLY]).exists()
    assert not [c for c in fake.CALLS if c[0] == "chat.update"]
    (event,) = _audit("slack.action")
    assert event.meta["state"] == "pending"  # 카드의 지금 상태 그대로


def test_a_string_result_keeps_the_old_behaviour(space: Workspace, recorder: Recorder) -> None:
    _click()
    worker.run_once("w")
    assert Outbox.objects.filter(topic=DRAW).count() == 1
    assert not Outbox.objects.filter(topic=REPLY).exists()


def test_a_handler_returning_none_still_redraws_the_card(
    space: Workspace, recorder: Recorder
) -> None:
    """옛 계약 — `None` 은 「바뀐 것 없음」이 아니다. 명시한 `UNCHANGED` 만 그리기를 건너뛴다."""
    with CARD_KINDS.override({"demo": _kind(recorder, None)}):
        _click()
        assert worker.run_once("w").done == 1
    assert Outbox.objects.filter(topic=DRAW).count() == 1
    (event,) = _audit("slack.action")
    assert event.meta["state"] is None
    assert not Outbox.objects.filter(topic=REPLY).exists()


def test_only_an_explicit_card_result_without_state_means_unchanged() -> None:
    from sandcorp_kit.slack.cards import is_unchanged

    assert is_unchanged(UNCHANGED) and is_unchanged(CardResult())
    assert not is_unchanged(None) and not is_unchanged("approved")
    assert not is_unchanged(CardResult("approved"))
    assert is_unchanged(CardResult(None, "답"))  # 답만 하는 결과도 상태는 그대로다


# --- #351 리뷰 3 — 본인 답을 쌓은 뒤의 실패·거부는 답도 그리기도 남기지 않는다 ---


def _effect_kind(recorder: Recorder) -> CardKind:
    from sandcorp_kit.audit.record import record_change

    def handle(ctx: CardAction) -> CardResult:
        record_change("demo.effect", target_type="demo", target_id=ctx.target_id, changes={})
        return CardResult("approved", "처리했어요")

    return CardKind("demo", "demo", handle, recorder.render)


@pytest.mark.parametrize("failing", ["redraw", "record_change"])
def test_a_failure_after_the_handler_leaves_no_reply_no_draw_and_no_effect(
    space: Workspace, recorder: Recorder, monkeypatch: pytest.MonkeyPatch, failing: str
) -> None:
    from sandcorp_kit.slack import interaction

    def boom(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("db hiccup")

    monkeypatch.setattr(interaction, failing, boom)
    with CARD_KINDS.override({"demo": _effect_kind(recorder)}):
        _click(response_url=RESPONSE_URL)
        assert worker.run_once("w").retried == 1
    assert not Outbox.objects.filter(topic__in=[REPLY, DRAW]).exists()
    assert not _audit("demo.effect") and not _audit("slack.action")
    assert Outbox.objects.get(topic="slack.interaction").status == "pending"


@pytest.mark.parametrize("where", ["after_queue", "redraw"])
def test_a_refusal_after_a_reply_was_queued_shows_only_the_refusal_text(
    space: Workspace, recorder: Recorder, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    from sandcorp_kit.core.errors import Rejected
    from sandcorp_kit.slack import interaction

    if where == "redraw":

        def refuse(*args: Any, **kwargs: Any) -> Any:
            raise Rejected("주문이 이미 닫혔어요")

        monkeypatch.setattr(interaction, "redraw", refuse)
    else:
        real = replies.queue

        def queue_then_refuse(*args: Any, **kwargs: Any) -> None:
            real(*args, **kwargs)  # 줄은 이미 쌓였다 — 거부가 그 줄도 되돌려야 한다
            raise Rejected("주문이 이미 닫혔어요")

        monkeypatch.setattr(replies, "queue", queue_then_refuse)
    with CARD_KINDS.override({"demo": _effect_kind(recorder)}):
        _click(response_url=RESPONSE_URL)
        assert worker.run_once("w").done == 1
    assert not Outbox.objects.filter(topic__in=[REPLY, DRAW]).exists()
    assert not _audit("demo.effect") and not _audit("slack.action")
    assert [e.text for e in space.fake.ephemerals] == ["주문이 이미 닫혔어요"]
    assert fake.RESPONSES == []


# --- #352-3 TEXTS ---


@pytest.mark.parametrize(
    ("key", "default"),
    [
        ("NO_ACCOUNT", replies.NO_ACCOUNT),
        ("GUEST", replies.GUEST),
        ("STALE", replies.STALE),
        ("FAILED", replies.FAILED),
        ("DISCONNECTED", replies.DISCONNECTED),
    ],
)
def test_texts_default_to_the_current_wording_and_are_replaceable(
    settings: Any, key: str, default: str
) -> None:
    assert replies.text(key) == default
    _settings(settings, TEXTS={key: "앱 A 문구"})
    assert replies.text(key) == "앱 A 문구"


def test_a_changed_no_account_text_reaches_the_person_who_clicked(
    space: Workspace, settings: Any
) -> None:
    _settings(settings, TEXTS={"NO_ACCOUNT": "앱 A 에 가입한 메일로 Slack 에 들어오세요."})
    fake.add_user(space.fake, "U0001", email="nobody@school.test")
    _click()
    worker.run_once("w")
    assert [e.text for e in space.fake.ephemerals] == ["앱 A 에 가입한 메일로 Slack 에 들어오세요."]


def test_the_startup_check_catches_an_unknown_texts_key(settings: Any) -> None:
    assert check_texts(None) == []
    _settings(settings, TEXTS={"NO_ACOUNT": "오타"})
    assert [str(m.id) for m in check_texts(None)] == ["kit_slack.E004"]
    _settings(settings, TEXTS={"GUEST": ""})
    assert [str(m.id) for m in check_texts(None)] == ["kit_slack.E004"]
    _settings(settings, TEXTS=["NO_ACCOUNT"])
    assert [str(m.id) for m in check_texts(None)] == ["kit_slack.E004"]


@pytest.mark.parametrize("blank", ["   ", "\t", "\n ", "\u3000"])
def test_a_whitespace_only_text_is_an_error_and_falls_back_to_the_default(
    settings: Any, blank: str
) -> None:
    _settings(settings, TEXTS={"GUEST": blank})
    assert [str(m.id) for m in check_texts(None)] == ["kit_slack.E004"]
    assert replies.text("GUEST") == replies.GUEST
    _settings(settings, TEXTS={"GUEST": " 앱 A 문구 "})
    assert check_texts(None) == [] and replies.text("GUEST") == " 앱 A 문구 "


# --- #364 알림 만료 ---


def _notify(space: Workspace, **kw: Any) -> SlackCard:
    with with_tenant(space.tenant):
        return posting.post_card(_principal(space.tenant), "demo", "order-9", "C0001", **kw)


def _fail_once(space: Workspace) -> None:
    space.fake.fail.append(Transient("ratelimited"))
    Outbox.objects.filter(topic=POST).update(due_at=NOW)
    worker.run_once("w")


def _posts() -> list[tuple[str, str, str]]:
    return [c for c in fake.CALLS if c[0] == "chat.postMessage"]


def test_an_expired_card_is_judged_just_before_the_retry_and_never_sent(
    space: Workspace,
) -> None:
    before = len(_posts())
    card = _notify(space, expires_after=timedelta(hours=2))
    _fail_once(space)  # 첫 시도는 일시 오류 → 재시도 대기
    assert Outbox.objects.get(topic=POST).status == "pending"  # 재시도 대기
    _advance(2 * 3600)  # 시각만 당긴다
    Outbox.objects.filter(topic=POST).update(due_at=NOW)
    assert worker.run_once("w").done == 1
    row = Outbox.objects.get(topic=POST)
    assert (row.status, row.last_error) == ("done", "card_expired")  # dead 가 아니다
    assert len(_posts()) == before  # 만료 뒤에는 Slack 을 부르지 않았다
    with with_tenant(space.tenant):
        found = SlackCard.objects.get(pk=card.pk)
    assert found.ts is None and found.expired_at == NOW + timedelta(hours=2)
    (event,) = _audit("slack.card_expired")
    assert event.meta["kind"] == "demo" and event.meta["target_id"] == "order-9"


def test_a_card_inside_its_lifetime_is_sent_as_before(space: Workspace) -> None:
    card = _notify(space, expires_after=timedelta(hours=2))
    _fail_once(space)
    _advance(2 * 3600 - 1)
    Outbox.objects.filter(topic=POST).update(due_at=NOW)
    worker.run_once("w")
    with with_tenant(space.tenant):
        found = SlackCard.objects.get(pk=card.pk)
    assert found.ts is not None and found.expired_at is None
    assert Outbox.objects.get(topic=POST).last_error != "card_expired"
    assert not _audit("slack.card_expired")


def test_the_setting_is_the_default_and_the_per_call_value_wins(
    space: Workspace, settings: Any
) -> None:
    assert conf.card_expires_after() is None
    _settings(settings, CARD_EXPIRES_AFTER="30m")
    assert conf.card_expires_after() == timedelta(minutes=30)
    default = _notify(space)
    own = _notify(space, expires_after=timedelta(hours=3))
    payloads = {r.payload["card_id"]: r.payload for r in Outbox.objects.filter(topic=POST)}
    assert payloads[default.pk]["expires_at"] == (NOW + timedelta(minutes=30)).isoformat()
    assert payloads[own.pk]["expires_at"] == (NOW + timedelta(hours=3)).isoformat()


def test_without_any_expiry_the_payload_and_behaviour_are_unchanged(space: Workspace) -> None:
    card = _notify(space)
    (row,) = Outbox.objects.filter(topic=POST)
    assert row.payload == {"card_id": card.pk}
    _advance(10 * 86400)
    worker.run_once("w")
    with with_tenant(space.tenant):
        assert SlackCard.objects.get(pk=card.pk).ts is not None


def test_an_expired_card_is_skipped_by_redraw_and_draw(space: Workspace) -> None:
    card = _notify(space, expires_after=timedelta(seconds=1))
    _advance(5)
    worker.run_once("w")
    with with_tenant(space.tenant):
        assert posting.redraw("demo", "order-9") == 0
    assert not Outbox.objects.filter(topic=DRAW).exists()
    with with_tenant(space.tenant):
        assert posting.settled(card.pk) and not posting.posted(card.pk)


def test_lookup_fills_card_expired_when_the_card_was_already_marked_expired(
    space: Workspace,
) -> None:
    """만료를 쓴 뒤 워커가 죽어 줄이 안 끝난 경우 — 정본 `expired_at` 에서 까닭을 채운다."""
    from sandcorp_kit.core.outbox import Seen
    from sandcorp_kit.slack.handlers import PostHandler

    card = _notify(space, expires_after=timedelta(hours=2))
    row = Outbox.objects.get(topic=POST)
    assert (row.last_error or "") == ""
    handler = PostHandler()
    with with_tenant(space.tenant):
        assert (
            handler.lookup(row) is Seen.NOT_FOUND and (row.last_error or "") == ""
        )  # 아직 안 올랐다
        SlackCard.objects.filter(pk=card.pk).update(expired_at=NOW)  # 만료를 썼다
        assert handler.lookup(row) is Seen.DONE
        assert row.last_error == "card_expired"
        SlackCard.objects.filter(pk=card.pk).update(expired_at=None, ts="1.1")  # 올랐다면 오류 없음
        row.last_error = ""
        assert handler.lookup(row) is Seen.DONE and row.last_error == ""


@pytest.mark.parametrize("value", ["", "2", "0h", "-1h", "1.5h", 7200, "2w"])
def test_a_malformed_card_expiry_is_a_config_error_and_a_startup_error(
    settings: Any, value: object
) -> None:
    assert check_card_expiry(None) == []
    _settings(settings, CARD_EXPIRES_AFTER=value)
    with pytest.raises(KitConfigError):
        conf.card_expires_after()
    assert [str(m.id) for m in check_card_expiry(None)] == ["kit_slack.E005"]


def test_a_non_positive_per_call_expiry_is_refused(space: Workspace) -> None:
    from django.core.exceptions import ImproperlyConfigured

    with pytest.raises(ImproperlyConfigured):
        _notify(space, expires_after=timedelta(0))
