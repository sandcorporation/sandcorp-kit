"""사람 잇기 거부·오래된 카드·앱 처리기 거부 — 처리기 0회, 누른 사람에게만 보이는 글.

벡터 `slack/link-denied.json` 이 거부마다 이유와 보이는 글을 정한다. 나머지는 글이 어디로 가는가
(그 사람·그 채널만, 채널 글 불변), 글을 못 올려도 일이 다시 돌지 않음, `STALE_AFTER` 읽기.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import pytest
from django.contrib.auth.models import User
from django.test import Client

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.core import worker
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import Conflict, KitConfigError, NotPermitted, Rejected, Transient
from sandcorp_kit.core.models import Membership, Outbox, Tenant
from sandcorp_kit.slack import conf, fake, replies
from sandcorp_kit.slack.cards import CARD_KINDS, CardAction, CardKind, CardView
from sandcorp_kit.slack.models import SlackCard
from tests.slack_helpers import (
    CHANNEL,
    EMAIL,
    NOW,
    TEAM,
    Recorder,
    Workspace,
    block_actions,
    form_body,
    post,
    signed,
)
from tests.vectors import Case, cases, load

LINK_DENIED = load("slack/link-denied.json")


def _click(*, client: Client | None = None, **kw: str) -> None:
    body = form_body(block_actions(**kw))
    assert post(body, signed(body), client=client).status_code == 200


def _reasons() -> list[object]:
    return [e.meta["reason"] for e in AuditEvent.objects.filter(action="slack.link_denied")]


def _age_card(space: Workspace, posted_at: datetime) -> None:
    with with_tenant(space.tenant):
        SlackCard.objects.filter(pk=space.card.pk).update(posted_at=posted_at)


def _seen_only_by(space: Workspace, user: str, *texts: str) -> None:
    """누른 사람(`user`)·그 채널에만 간 글이 정확히 `texts` 이고 채널 글은 그대로다."""
    assert [(e.channel, e.user, e.text) for e in space.fake.ephemerals] == [
        (CHANNEL, user, text) for text in texts
    ]
    assert [c for c in fake.CALLS if c[0] == "chat.postMessage"] == [
        ("chat.postMessage", CHANNEL, space.card.ts)
    ]  # 게시는 연결 때 한 번뿐 — 채널에 새 글 없음
    assert space.fake.messages[(CHANNEL, space.card.ts or "")].text == "주문"


@pytest.mark.parametrize(
    "case", cases(LINK_DENIED, {"slack_user", "user_team", "members"}), ids=lambda c: c["name"]
)
def test_every_denial_ends_with_zero_handler_calls_and_one_private_text(
    case: Case, space: Workspace, recorder: Recorder, dasom: Tenant
) -> None:
    fixture = LINK_DENIED["fixtures"]["installation"]
    assert (fixture["team_id"], fixture["channel"], fixture["slack_user_id"]) == (
        TEAM,
        CHANNEL,
        "U0001",
    )
    spec = case["slack_user"]
    fake.add_user(
        space.fake,
        "U0001",
        email=spec["email"],
        restricted=spec.get("restricted", False),
        ultra_restricted=spec.get("ultra_restricted", False),
        deleted=spec.get("deleted", False),
        bot=spec.get("bot", False),
    )
    Membership.objects.all().delete()
    for index, item in enumerate(case["members"]):
        user = User.objects.create(
            username=f"m{index}", email=item["email"], is_active=item.get("user_active", True)
        )
        tenant = dasom if item.get("tenant") == "dasom" else space.tenant
        Membership.objects.create(tenant=tenant, user=user, status=item.get("membership", "active"))

    _click(user_team=case.get("user_team", TEAM))
    assert worker.run_once("w").done == 1

    expect = case["expect"]
    if expect.get("linked"):
        assert len(recorder.actions) == 1 and space.fake.ephemerals == []
        assert _reasons() == []
        return
    assert recorder.actions == []
    assert _reasons() == [expect["reason"]]
    _seen_only_by(space, "U0001", expect["ephemeral"])
    assert not Outbox.objects.filter(topic="slack.card.draw").exists()
    assert not AuditEvent.objects.filter(action="slack.action").exists()


def test_the_visible_text_does_not_tell_apart_the_account_cases() -> None:
    texts = {replies.denial_text(r) for r in ("wrong_team", "no_member", "ambiguous")}
    assert texts == {replies.NO_ACCOUNT}
    assert replies.denial_text("guest") == replies.GUEST != replies.NO_ACCOUNT
    shown = replies.NO_ACCOUNT + replies.GUEST
    assert "@" not in shown and EMAIL not in shown


def test_a_forged_tenant_header_changes_nothing_about_where_the_text_goes(
    space: Workspace, recorder: Recorder, dasom: Tenant
) -> None:
    fake.add_user(space.fake, "U0001", email="nobody@school.test")
    _click(client=Client(headers={"X-Tenant": dasom.slug}))
    worker.run_once("w")
    assert _reasons() == ["no_member"] and recorder.actions == []
    _seen_only_by(space, "U0001", replies.NO_ACCOUNT)
    assert Outbox.objects.get(topic="slack.interaction").tenant == space.tenant


def test_a_card_older_than_stale_after_asks_for_the_web_and_calls_nothing(
    space: Workspace, recorder: Recorder
) -> None:
    _age_card(space, NOW - conf.DEFAULT_STALE_AFTER - timedelta(seconds=1))
    _click()
    assert worker.run_once("w").done == 1
    assert recorder.actions == [] and _reasons() == []
    _seen_only_by(space, "U0001", replies.STALE)
    assert not Outbox.objects.filter(topic="slack.card.draw").exists()


def test_a_card_exactly_stale_after_old_still_works(space: Workspace, recorder: Recorder) -> None:
    _age_card(space, NOW - conf.DEFAULT_STALE_AFTER)
    _click()
    worker.run_once("w")
    assert len(recorder.actions) == 1 and space.fake.ephemerals == []


def test_an_unlinked_person_hears_the_account_text_even_on_a_stale_card(
    space: Workspace, recorder: Recorder
) -> None:
    """사람 잇기가 먼저다 — 오래된 카드 안내로 계정 유무를 가르지 않는다."""
    _age_card(space, NOW - timedelta(days=3))
    fake.add_user(space.fake, "U0001", email="nobody@school.test")
    _click()
    worker.run_once("w")
    _seen_only_by(space, "U0001", replies.NO_ACCOUNT)


class Refusing:
    """처리기가 거부를 올리는 카드 종류 — 올리기 전에 쓰던 감사 한 줄이 되돌려지는지도 본다."""

    def __init__(self, error: Exception, space: Workspace | None = None) -> None:
        self.error, self.space, self.calls = error, space, 0

    def handle(self, ctx: CardAction) -> str:
        from sandcorp_kit.audit.record import record_change

        self.calls += 1
        record_change("demo.half_done", target_type="demo", target_id="1", changes={})
        if self.space is not None:
            self.space.fake.fail.append(Transient("ratelimited"))  # 그다음 ephemeral 호출이 실패
        raise self.error

    def render(self, tenant: Tenant, target_id: str) -> CardView:
        return CardView("x", "x")

    def kind(self) -> CardKind:
        return CardKind("demo", "demo", self.handle, self.render)


@pytest.mark.parametrize(
    "error",
    [
        NotPermitted("이 주문을 승인할 권한이 없습니다."),
        Rejected("이미 처리된 주문입니다."),
        Conflict("다른 사람이 먼저 바꿨습니다."),
    ],
    ids=["not_permitted", "rejected", "conflict"],
)
def test_an_app_refusal_is_shown_only_to_the_clicker_and_does_not_redraw(
    space: Workspace, error: Exception
) -> None:
    refusing = Refusing(error)
    with CARD_KINDS.override({"demo": refusing.kind()}):
        _click()
        assert worker.run_once("w").done == 1
    assert refusing.calls == 1
    _seen_only_by(space, "U0001", str(error))
    assert not AuditEvent.objects.filter(action__in=("slack.action", "demo.half_done")).exists()
    assert not Outbox.objects.filter(topic="slack.card.draw").exists()
    assert _reasons() == []


def test_an_empty_refusal_message_falls_back_to_a_plain_text(space: Workspace) -> None:
    refusing = Refusing(Rejected(""))
    with CARD_KINDS.override({"demo": refusing.kind()}):
        _click()
        worker.run_once("w")
    _seen_only_by(space, "U0001", replies.FAILED)


def test_a_failed_private_text_does_not_run_the_handler_again(space: Workspace) -> None:
    refusing = Refusing(Rejected("안 됩니다."), space)
    with CARD_KINDS.override({"demo": refusing.kind()}):
        _click()
        tally = worker.run_once("w")
        assert (tally.done, tally.retried, tally.dead) == (1, 0, 0)
        assert worker.run_once("w").done == 0
    assert refusing.calls == 1 and space.fake.ephemerals == []


def test_a_failed_private_text_after_a_link_denial_is_swallowed_too(
    space: Workspace, recorder: Recorder
) -> None:
    _click(user_team="T7777")  # wrong_team 은 users.info 를 부르지 않아 첫 Slack 호출이 글이다
    space.fake.fail.append(Transient("ratelimited"))
    tally = worker.run_once("w")
    assert (tally.done, tally.retried) == (1, 0)
    assert _reasons() == ["wrong_team"] and recorder.actions == []
    assert space.fake.ephemerals == []


def test_a_transient_handler_error_is_retried_without_a_private_text(space: Workspace) -> None:
    refusing = Refusing(Transient("잠시 뒤"))
    with CARD_KINDS.override({"demo": refusing.kind()}):
        _click()
        assert worker.run_once("w").retried == 1
    assert space.fake.ephemerals == []
    assert not AuditEvent.objects.filter(action="demo.half_done").exists()  # 이 시도는 되돌려졌다


def test_the_private_text_never_carries_a_secret(space: Workspace, recorder: Recorder) -> None:
    fake.add_user(space.fake, "U0001", email="nobody@school.test", restricted=True)
    _click()
    worker.run_once("w")
    (sent,) = space.fake.ephemerals
    assert "xoxb" not in sent.text and "nobody" not in sent.text
    dumped = repr(list(AuditEvent.objects.values("meta"))) + repr(
        list(Outbox.objects.values("payload", "last_error"))
    )
    assert "nobody@school.test" not in dumped


@pytest.mark.parametrize(
    ("value", "seconds"),
    [(None, 7200), ("2h", 7200), ("30m", 1800), ("90s", 90), ("1d", 86400)],
)
def test_stale_after_reads_the_setting(settings: Any, value: str | None, seconds: int) -> None:
    slack = {} if value is None else {"STALE_AFTER": value}
    settings.SANDCORP_KIT = {**settings.SANDCORP_KIT, "SLACK": slack}
    assert conf.stale_after() == timedelta(seconds=seconds)


@pytest.mark.parametrize("value", ["", "2", "h", "2 h", "-1h", "0h", "1.5h", 7200, "2w"])
def test_a_malformed_stale_after_is_a_config_error(settings: Any, value: object) -> None:
    settings.SANDCORP_KIT = {**settings.SANDCORP_KIT, "SLACK": {"STALE_AFTER": value}}
    with pytest.raises(KitConfigError):
        conf.stale_after()
