"""데모 시나리오 — Slack 카드의 승인 단추를 누르면 앱 처리기가 불리고 카드가 다시 그려진다.

서명된 `block_actions` 하나가 들어오면 서명을 확인하고 `team.id` 로 테넌트를 정해 빈 200 으로
답한다. 일은 Outbox 한 줄로 넘어가고, 워커가 이어 준 교사로 앱이 등록한 처리기를 한 번 부른 뒤
카드를 한 번 `chat.update` 한다. 같은 요청이 다시 와도 처리기는 한 번이다. 다른 team 의 요청은
아무 일도 만들지 않는다. 연결된 계정이 없는 사람의 단추는 처리기를 부르지 않고 그 사람에게만
보이는 글 하나로 끝난다. 관리자가 OAuth 로 연결하고 끊는 한 바퀴도 있다.
카드를 보내는 쪽 — 앱이 올린 카드는 일시 오류 두 번 뒤에 올라가고, 상태가 두 번 바뀌어 다시 그리기가
두 줄 쌓였을 때 늦게 도는 옛 줄은 건너뛰며, 관리자는 봇이 든 채널 목록을 읽는다.
토큰이 무효가 되면(앱 제거 사건 또는 `invalid_auth`) 설치는 `needs_reconnect` 로 멈추고 카드
보내기는 `dead` 가 되며, 같은 테넌트가 다시 설치하면 같은 줄이 연결로 돌아와 카드가 다시 올라간다.
빈 곳 셋(#351·#352·#364) — 처리기가 본인 답을 남기거나 「바뀐 것 없음」을 알리고, 못 올린 알림은
만료로 버려지며, 끊을 때 토큰이 폐기되고 끊긴 team 의 단추는 본인 답을 받는다.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import pytest

from sandcorp_kit.core import worker
from sandcorp_kit.core.clock import FixedClock, clock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import NotFound, Transient
from sandcorp_kit.core.models import Outbox, Tenant
from sandcorp_kit.core.principal import SESSION_ISSUER, Principal
from sandcorp_kit.slack import fake, posting, replies
from sandcorp_kit.slack.cards import CARD_KINDS, UNCHANGED, CardKind, CardResult
from sandcorp_kit.slack.client import SlackClient
from sandcorp_kit.slack.models import SlackCard, SlackInstallation
from tests.slack_helpers import (
    DISCONNECT,
    EMAIL,
    NOW,
    RESPONSE_URL,
    TEAM,
    TOKEN,
    Recorder,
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


def test_the_app_posts_a_card_through_two_failures_then_redraws_it_and_skips_the_old_draw(
    recorder: Recorder,
) -> None:
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛")
    space = connect(hanbit)
    recorder.states["order-2"] = "open"
    asker = Principal(
        iss=SESSION_ISSUER, sub="9", kind="user", via="web", user_id="9", tenant_id=hanbit.pk
    )
    with with_tenant(hanbit):
        card = posting.post_card(asker, "demo", "order-2", "C0001")

    def due(topic: str) -> None:
        Outbox.objects.filter(topic=topic).update(due_at=NOW)

    for _ in range(2):  # 일시 오류 두 번 — 그때마다 다시 시도 줄에 선다
        space.fake.fail.append(Transient("ratelimited"))
        due("slack.card.post")
        assert worker.run_once("w").retried == 1
    due("slack.card.post")
    assert worker.run_once("w").done == 1
    with with_tenant(hanbit):
        posted = SlackCard.objects.get(pk=card.pk)
    assert (posted.last_state, posted.posted_at) == ("open", NOW) and posted.ts
    assert space.fake.messages[("C0001", posted.ts)].text == "주문 order-2: open"

    with with_tenant(hanbit):  # 상태가 두 번 바뀐다 — 앱이 그때마다 다시 그리라고 한다
        recorder.states["order-2"] = "paid"
        assert posting.redraw("demo", "order-2") == 1
        recorder.states["order-2"] = "shipped"
        assert posting.redraw("demo", "order-2") == 1
    keys = sorted(
        Outbox.objects.filter(topic="slack.card.draw").values_list("idempotency_key", flat=True)
    )
    assert keys == [f"{card.pk}:1", f"{card.pk}:2"]
    Outbox.objects.filter(idempotency_key=f"{card.pk}:1").update(due_at=NOW + timedelta(hours=1))
    assert worker.run_once("w").done == 1  # 순번 2 가 먼저 돈다 — 현재 상태 `shipped` 로 그린다
    due("slack.card.draw")
    assert worker.run_once("w").done == 1  # 늦게 도는 순번 1 은 건너뛴다
    message = space.fake.messages[("C0001", posted.ts)]
    assert (message.text, message.updates) == ("주문 order-2: shipped", 1)
    with with_tenant(hanbit):
        final = SlackCard.objects.get(pk=card.pk)
    assert (final.last_state, final.draw_seq, final.drawn_seq) == ("shipped", 2, 2)


def test_a_reader_lists_the_channels_the_bot_is_in(recorder: Recorder) -> None:
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛")
    space = connect(hanbit)
    space.fake.channels["C0002"] = True
    space.fake.names.update({"C0001": "general", "C0002": "orders"})
    reply = manager(hanbit, "kim", "slack.read").get(
        "/kit/slack/channels/", headers=tenant_header(hanbit)
    )
    assert reply.status_code == 200
    assert [c["name"] for c in reply.json()["channels"]] == ["general", "orders"]


def test_an_uninstalled_app_stops_the_cards_and_a_reinstall_resumes_them(
    recorder: Recorder,
) -> None:
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛")
    space = connect(hanbit)
    asker = Principal(
        iss=SESSION_ISSUER, sub="9", kind="user", via="web", user_id="9", tenant_id=hanbit.pk
    )
    with with_tenant(hanbit):
        queued = posting.post_card(asker, "demo", "order-2", "C0001")

    gone = event_body({"type": "app_uninstalled"})  # Slack 가 앱 제거를 알린다
    assert post_events(gone, signed(gone)).status_code == 200
    assert post_events(gone, signed(gone)).status_code == 200  # 재전송은 한 번만 듣는다
    row = SlackInstallation.objects.get(pk=space.installation.pk)
    assert (row.status, row.reconnect_reason) == ("needs_reconnect", "app_uninstalled")

    assert worker.run_once("w").dead == 1  # 기다리던 카드는 Slack 을 부르지 않고 dead
    with with_tenant(hanbit):
        assert SlackCard.objects.get(pk=queued.pk).ts is None
        with pytest.raises(NotFound):
            posting.post_card(asker, "demo", "order-3", "C0001")

    fake.grant("code-2", TEAM, bot_token="xoxb-new-granted-token")
    fake.WORKSPACES["xoxb-new-granted-token"] = space.fake  # 같은 작업 공간, 새 토큰
    owner = manager(hanbit)
    state = start_install(owner, hanbit)
    assert callback(owner, code="code-2", state=state) == (302, {"slack": "connected"})
    row = SlackInstallation.objects.get(pk=space.installation.pk)  # 새 줄이 아니라 같은 줄
    assert (row.status, row.reconnect_reason, SlackInstallation.objects.count()) == (
        "connected",
        "",
        1,
    )
    with with_tenant(hanbit):
        again = posting.post_card(asker, "demo", "order-3", "C0001")
    assert worker.run_once("w").done == 1
    with with_tenant(hanbit):
        assert SlackCard.objects.get(pk=again.pk).ts


def test_the_demo_seed_connects_the_demo_tenant_and_an_operator_reads_and_ends_it() -> None:
    from io import StringIO

    from django.core.management import call_command

    call_command("demo_seed", password="pw-for-test")
    call_command("demo_seed", password="pw-for-test")  # 다시 돌려도 설치 줄은 하나
    assert SlackInstallation.objects.filter(tenant__slug="hanbit").count() == 1

    def run(*args: str) -> str:
        out = StringIO()
        call_command("kit_slack", *args, stdout=out)
        return out.getvalue()

    assert run("status") == "hanbit T0HANBIT01 connected\n"
    assert "xoxb" not in run("status")
    run("disconnect", "--tenant", "hanbit")
    assert run("status") == "hanbit T0HANBIT01 disconnected\n"


def test_the_three_gaps_close_in_one_workspace_story(
    recorder: Recorder, django_capture_on_commit_callbacks: Any
) -> None:
    """연결(팀 이름) → 본인 답·바뀐 것 없음 → 알림 만료 → 끊기(폐기) → 끊긴 단추."""
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛")
    teacher(hanbit)
    owner = manager(hanbit)
    found = fake.grant("code-1", TEAM, bot_token=TOKEN, team_name="한빛 학교")
    fake.add_user(found, "U0001", email=EMAIL)
    assert callback(owner, code="code-1", state=start_install(owner, hanbit))[1] == {
        "slack": "connected"
    }
    installation = SlackInstallation.objects.get()
    assert installation.team_name == "한빛 학교"
    asker = Principal(
        iss=SESSION_ISSUER, sub="9", kind="user", via="web", user_id="9", tenant_id=hanbit.pk
    )
    with with_tenant(hanbit):
        card = SlackCard.objects.create(
            tenant=hanbit,
            installation=installation,
            target_kind="demo",
            target_id="order-1",
            channel="C0001",
            ts=SlackClient(installation).post_message("C0001", "주문").ts,
            posted_at=NOW,
            last_state="pending",
        )
    outcomes: list[CardResult] = [CardResult("approved", "이미 처리한 주문이에요"), UNCHANGED]

    def handle(ctx: object) -> CardResult:
        return outcomes.pop(0)

    with CARD_KINDS.override({"demo": CardKind("demo", "demo", handle, recorder.render)}):
        for trigger in ("t-1", "t-2"):
            body = form_body(block_actions(trigger=trigger, response_url=RESPONSE_URL))
            assert post(body, signed(body)).status_code == 200
            worker.run_once("w")  # 눌림 → 답·그리기 줄까지
    assert Outbox.objects.filter(topic="slack.card.draw").count() == 1  # 둘째(바뀐 것 없음)는 0
    assert [r.text for r in fake.RESPONSES] == ["이미 처리한 주문이에요"]
    assert [c for c in fake.CALLS if c[0] == "chat.update"] == [("chat.update", "C0001", card.ts)]

    with with_tenant(hanbit):  # 못 올린 알림: 2시간 안에 못 오르면 버린다
        late = posting.post_card(
            asker, "demo", "order-2", "C0001", expires_after=timedelta(hours=2)
        )
    fake.WORKSPACES[TOKEN].fail.append(Transient("ratelimited"))
    worker.run_once("w")
    posts = len([c for c in fake.CALLS if c[0] == "chat.postMessage"])
    now = clock()
    assert isinstance(now, FixedClock)
    now.advance(2 * 3600)  # 기다리지 않고 시각만 당긴다
    Outbox.objects.filter(topic="slack.card.post").update(due_at=NOW)
    worker.run_once("w")
    assert len([c for c in fake.CALLS if c[0] == "chat.postMessage"]) == posts
    row = Outbox.objects.filter(topic="slack.card.post").latest("created_at")
    assert (row.status, row.last_error) == ("done", "card_expired")
    with with_tenant(hanbit):
        assert SlackCard.objects.get(pk=late.pk).expired_at is not None

    with django_capture_on_commit_callbacks(execute=True):  # 폐기는 끊기가 커밋된 뒤에 나간다
        assert owner.post(DISCONNECT, headers=tenant_header(hanbit)).status_code == 200
    assert ("auth.revoke", "", "") in fake.CALLS  # 토큰은 Slack 쪽에서도 폐기됐다
    body = form_body(block_actions(trigger="t-3", response_url=RESPONSE_URL))
    assert post(body, signed(body, ts=str(int(now.now().timestamp())))).status_code == 200
    worker.run_once("w")
    assert [r.text for r in fake.RESPONSES][-1] == replies.DISCONNECTED
