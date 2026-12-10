"""데모 시나리오 — Slack 카드의 승인 단추를 누르면 앱 처리기가 불리고 카드가 다시 그려진다.

서명된 `block_actions` 하나가 들어오면 서명을 확인하고 `team.id` 로 테넌트를 정해 빈 200 으로
답한다. 일은 Outbox 한 줄로 넘어가고, 워커가 이어 준 교사로 앱이 등록한 처리기를 한 번 부른 뒤
카드를 한 번 `chat.update` 한다. 같은 요청이 다시 와도 처리기는 한 번이다. 다른 team 의 요청은
아무 일도 만들지 않는다. 연결된 계정이 없는 사람의 단추는 처리기를 부르지 않고 그 사람에게만
보이는 글 하나로 끝난다. 관리자가 OAuth 로 연결하고 끊는 한 바퀴도 있다.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from sandcorp_kit.core import worker
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Outbox, Tenant
from sandcorp_kit.slack import fake, replies
from sandcorp_kit.slack.cards import CARD_KINDS
from sandcorp_kit.slack.models import SlackCard, SlackInstallation
from tests.slack_helpers import (
    DISCONNECT,
    NOW,
    TEAM,
    TOKEN,
    Recorder,
    block_actions,
    callback,
    connect,
    form_body,
    manager,
    post,
    signed,
    start_install,
    teacher,
    tenant_header,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def recorder() -> Iterator[Recorder]:
    found = Recorder()
    fake.reset()
    with use_clock(FixedClock(NOW)), CARD_KINDS.override({"demo": found.kind()}):
        yield found
    fake.reset()


def test_a_signed_approve_click_runs_the_handler_once_and_redraws_the_card(
    recorder: Recorder,
) -> None:
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛")
    teacher(hanbit)
    space = connect(hanbit)

    body = form_body(block_actions())
    answer = post(body, signed(body))
    assert answer.status_code == 200 and answer.content == b""
    (row,) = Outbox.objects.filter(topic="slack.interaction")
    assert row.tenant == hanbit

    assert post(body, signed(body)).status_code == 200  # Slack 재전송
    assert Outbox.objects.filter(topic="slack.interaction").count() == 1

    assert worker.run_once("w").done == 1
    assert worker.run_once("w").done == 1
    assert [a.action for a in recorder.actions] == ["approve"]
    assert [c for c in fake.CALLS if c[0] == "chat.update"] == [
        ("chat.update", "C0001", space.card.ts)
    ]
    with with_tenant(hanbit):
        assert SlackCard.objects.get(pk=space.card.pk).last_state == "approved"


def test_a_click_from_another_team_does_nothing(recorder: Recorder) -> None:
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛")
    teacher(hanbit)
    connect(hanbit)
    body = form_body(block_actions(team="T9999"))
    answer = post(body, signed(body))
    assert answer.status_code == 200 and answer.content == b""
    assert not Outbox.objects.exists() and worker.run_once("w").done == 0
    assert recorder.actions == []


def test_a_person_without_an_account_is_told_privately_and_nothing_runs(
    recorder: Recorder,
) -> None:
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛")
    teacher(hanbit)  # 메일이 U0001 과 같은 교사
    space = connect(hanbit)
    fake.add_user(space.fake, "U0002", email="visitor@school.test")

    body = form_body(block_actions(user="U0002"))
    assert post(body, signed(body)).status_code == 200
    assert worker.run_once("w").done == 1
    assert recorder.actions == [] and not Outbox.objects.filter(topic="slack.card.draw").exists()
    assert [(e.channel, e.user, e.text) for e in space.fake.ephemerals] == [
        ("C0001", "U0002", replies.NO_ACCOUNT)
    ]


def test_a_manager_installs_slack_through_oauth_and_later_disconnects(recorder: Recorder) -> None:
    """설치 → 단추 동작 → 연결 끊기: 끊은 뒤의 서명된 단추는 아무 일도 만들지 않는다."""
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛")
    teacher(hanbit)
    owner = manager(hanbit)

    fake.grant("code-1", TEAM, bot_token=TOKEN)
    state = start_install(owner, hanbit)
    assert callback(owner, code="code-1", state=state) == (302, {"slack": "connected"})
    assert SlackInstallation.objects.get().status == "connected"

    body = form_body(block_actions())
    assert post(body, signed(body)).status_code == 200
    assert Outbox.objects.filter(topic="slack.interaction").count() == 1

    assert owner.post(DISCONNECT, headers=tenant_header(hanbit)).status_code == 200
    again = form_body(block_actions(trigger="trigger-2"))
    assert post(again, signed(again)).status_code == 200
    assert Outbox.objects.filter(topic="slack.interaction").count() == 1
    assert SlackInstallation.objects.get().status == "disconnected"
