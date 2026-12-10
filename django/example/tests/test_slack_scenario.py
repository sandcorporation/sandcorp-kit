"""데모 시나리오 — Slack 카드의 승인 단추를 누르면 앱 처리기가 불리고 카드가 다시 그려진다.

서명된 `block_actions` 하나가 들어오면 서명을 확인하고 `team.id` 로 테넌트를 정해 빈 200 으로
답한다. 일은 Outbox 한 줄로 넘어가고, 워커가 이어 준 교사로 앱이 등록한 처리기를 한 번 부른 뒤
카드를 한 번 `chat.update` 한다. 같은 요청이 다시 와도 처리기는 한 번이다. 다른 team 의 요청은
아무 일도 만들지 않는다.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from sandcorp_kit.core import worker
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Outbox, Tenant
from sandcorp_kit.slack import fake
from sandcorp_kit.slack.cards import CARD_KINDS
from sandcorp_kit.slack.models import SlackCard
from tests.slack_helpers import (
    NOW,
    Recorder,
    block_actions,
    connect,
    form_body,
    post,
    signed,
    teacher,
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
