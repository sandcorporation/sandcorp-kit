"""카드 보내기·다시 그리기·채널 목록(H04) — 재시도 표·옛 순번 건너뜀·채널 오류·`slack.read`.

벡터 `slack/card-delivery.json` 실행기를 겸한다. fake 어댑터만 쓰고 시각은 `FixedClock` 이다.
"""

from __future__ import annotations

import pytest

from sandcorp_kit.core import outbox, worker
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import NotFound, NotPermitted, Rejected, Transient
from sandcorp_kit.core.models import Outbox, Tenant
from sandcorp_kit.core.principal import SESSION_ISSUER, Principal
from sandcorp_kit.slack import drawing, fake, posting, service
from sandcorp_kit.slack.models import SlackCard
from tests.slack_helpers import NOW, Recorder, Workspace, connect, manager, tenant_header
from tests.vectors import load

DELIVERY = load("slack/card-delivery.json")
POST = "slack.card.post"
DRAW = "slack.card.draw"


def principal(tenant: Tenant, *scopes: str) -> Principal:
    return Principal(
        iss=SESSION_ISSUER,
        sub="9",
        kind="user",
        via="web",
        user_id="9",
        tenant_id=tenant.pk,
        scopes=frozenset(scopes),
    )


def _post(space: Workspace, channel: str = "C0001", target: str = "order-2") -> SlackCard:
    with with_tenant(space.tenant):
        return posting.post_card(principal(space.tenant), "demo", target, channel)


def _card(space: Workspace, card: SlackCard) -> SlackCard:
    with with_tenant(space.tenant):
        return SlackCard.objects.get(pk=card.pk)


def _due(topic: str) -> None:
    Outbox.objects.filter(topic=topic).update(due_at=NOW)


@pytest.mark.parametrize("case", DELIVERY["post"], ids=lambda case: case["name"])
def test_delivery_vector_post(
    space: Workspace, recorder: Recorder, case: dict[str, object]
) -> None:
    for channel in DELIVERY["fixtures"]["channels_without_the_bot"]:
        space.fake.channels[channel] = False
    card = _post(space, str(case["channel"]))
    expect = case["expect"]
    assert isinstance(expect, dict)
    for run in range(int(str(case["runs"]))):
        if run < int(str(case["transient_failures"])):
            space.fake.fail.append(Transient("ratelimited"))
        _due(POST)
        worker.run_once("w")
    row = Outbox.objects.get(topic=POST)
    assert (row.status, row.attempts) == (expect["status"], expect["attempts"])
    assert (_card(space, card).ts is not None) == expect["posted"]
    if "error" in expect:
        assert str(expect["error"]) in row.last_error


def test_post_card_writes_the_card_and_one_outbox_row(space: Workspace, recorder: Recorder) -> None:
    card = _post(space)
    assert (card.ts, card.posted_at, card.channel) == (None, None, "C0001")
    (row,) = Outbox.objects.filter(topic=POST)
    assert row.idempotency_key == f"slack.post:{card.pk}" and row.tenant_id == space.tenant.pk
    assert row.payload == {"card_id": card.pk}
    with with_tenant(space.tenant):  # 같은 키는 행 하나
        outbox.enqueue(POST, {"card_id": card.pk}, idempotency_key=f"slack.post:{card.pk}")
    assert Outbox.objects.filter(topic=POST).count() == 1


def test_the_worker_posts_the_current_state_and_stamps_the_card(
    space: Workspace, recorder: Recorder
) -> None:
    recorder.states["order-2"] = "open"
    card = _post(space)
    assert worker.run_once("w").done == 1
    done = _card(space, card)
    assert (done.channel, done.last_state, done.posted_at) == ("C0001", "open", NOW)
    assert space.fake.messages[("C0001", done.ts or "")].text == "주문 order-2: open"


def test_a_posted_card_is_not_posted_twice(space: Workspace, recorder: Recorder) -> None:
    from sandcorp_kit.slack.handlers import PostHandler

    card = _post(space)
    row = Outbox.objects.get(topic=POST)
    handler = PostHandler()
    with with_tenant(space.tenant):
        assert handler.lookup(row).name == "NOT_FOUND"  # 아직 안 올랐다 — 다시 올린다
        posting.post(row.payload)
        assert handler.lookup(row).name == "DONE"  # `ts` 가 있다 — 올리지 않는다
        posting.post(row.payload)
    assert [c[0] for c in fake.CALLS].count("chat.postMessage") == 2  # 연결 때 하나 + 이 카드 하나
    assert _card(space, card).ts is not None


def test_a_dead_post_leaves_the_card_unposted_and_a_late_redraw_waits(
    space: Workspace, recorder: Recorder
) -> None:
    card = _post(space, "C9999")  # 없는 채널
    with with_tenant(space.tenant):
        assert posting.redraw("demo", "order-2") == 1
    tally = worker.run_once("w")
    # 게시는 channel_not_found 로 dead, 다시 그리기는 올라간 적이 없어 기다린다(재시도)
    assert (tally.dead, tally.retried) == (1, 1)
    assert _card(space, card).ts is None
    assert [c for c in fake.CALLS if c[0] == "chat.update"] == []


@pytest.mark.parametrize("case", DELIVERY["draw"], ids=lambda case: case["name"])
def test_delivery_vector_draw(
    space: Workspace, recorder: Recorder, case: dict[str, object]
) -> None:
    expect = case["expect"]
    assert isinstance(expect, dict)
    with with_tenant(space.tenant):
        SlackCard.objects.filter(pk=space.card.pk).update(
            draw_seq=int(str(case["seq"])), drawn_seq=int(str(case["drawn_seq"]))
        )
        drawing.draw({"card_id": space.card.pk, "seq": case["seq"]})
    updates = space.fake.messages[("C0001", space.card.ts or "")].updates
    assert (updates == 1) == expect["updated"]
    assert _card(space, space.card).drawn_seq == expect["drawn_seq"]


def test_post_card_refusals(space: Workspace, recorder: Recorder, dasom: Tenant) -> None:
    with with_tenant(dasom), pytest.raises(NotFound) as none:  # 연결 없는 테넌트
        posting.post_card(principal(dasom), "demo", "order-2", "C0001")
    assert none.value.code == "slack_not_connected"
    with with_tenant(space.tenant):
        with pytest.raises(NotPermitted) as other:  # 다른 테넌트에서 받은 주체
            posting.post_card(principal(dasom), "demo", "order-2", "C0001")
        assert other.value.code == "slack_tenant"
        with pytest.raises(Rejected):
            posting.post_card(principal(space.tenant), "demo", "order-2", "")
        with pytest.raises(Exception, match="등록하지 않은"):
            posting.post_card(principal(space.tenant), "unknown", "x", "C0001")
    assert not Outbox.objects.filter(topic=POST).exists()
    with with_tenant(space.tenant):
        assert SlackCard.objects.filter(target_id="order-2").count() == 0


def test_a_disconnected_installation_is_never_called(space: Workspace, recorder: Recorder) -> None:
    card = _post(space)
    with with_tenant(space.tenant):
        service.disconnect(principal(space.tenant, "slack.manage"))
    before = list(fake.CALLS)
    assert worker.run_once("w").dead == 1
    assert before == fake.CALLS and _card(space, card).ts is None


def test_redraw_touches_only_this_targets_cards_of_this_tenant(
    space: Workspace, recorder: Recorder, dasom: Tenant
) -> None:
    other = connect(dasom, team="T0002", token="xoxb-fake-token-2")
    with with_tenant(space.tenant):
        assert posting.redraw("demo", "nothing") == 0
        assert posting.redraw("demo", "order-1") == 1
    keys = list(Outbox.objects.filter(topic=DRAW).values_list("idempotency_key", "tenant_id"))
    assert keys == [(f"{space.card.pk}:1", space.tenant.pk)]
    with with_tenant(dasom):
        assert posting.redraw("demo", "order-1") == 1  # 같은 대상 이름이어도 자기 카드만
    assert Outbox.objects.filter(topic=DRAW, tenant=dasom).count() == 1
    assert other.card.pk != space.card.pk


def test_redraw_needs_a_connected_installation(hanbit: Tenant, recorder: Recorder) -> None:
    with with_tenant(hanbit), pytest.raises(NotFound) as none:
        posting.redraw("demo", "order-1")
    assert none.value.code == "slack_not_connected"


def test_refresh_channels_lists_the_public_channels_the_bot_is_in(
    space: Workspace, recorder: Recorder
) -> None:
    space.fake.channels.update({"C0002": True, "C0003": False})
    space.fake.names.update({"C0001": "general", "C0002": "orders"})
    with with_tenant(space.tenant):
        found = posting.refresh_channels(principal(space.tenant, "slack.read"))
    assert [(c.id, c.name) for c in found] == [("C0001", "general"), ("C0002", "orders")]
    with with_tenant(space.tenant):  # 저장하지 않는다
        assert not SlackCard.objects.exclude(pk=space.card.pk).exists()


def test_refresh_channels_refusals(space: Workspace, recorder: Recorder, dasom: Tenant) -> None:
    with with_tenant(space.tenant):
        with pytest.raises(NotPermitted) as scope:
            posting.refresh_channels(principal(space.tenant, "slack.manage"))
        assert scope.value.code == "insufficient_scope"
        with pytest.raises(NotPermitted) as other:
            posting.refresh_channels(principal(dasom, "slack.read"))
        assert other.value.code == "slack_tenant"
    with with_tenant(dasom), pytest.raises(NotFound):
        posting.refresh_channels(principal(dasom, "slack.read"))


CHANNELS = "/kit/slack/channels/"


def test_the_channels_route_answers_a_reader_only(
    space: Workspace, recorder: Recorder, hanbit: Tenant, dasom: Tenant
) -> None:
    space.fake.names["C0001"] = "general"
    reader = manager(hanbit, "kim", "slack.read")
    reply = reader.get(CHANNELS, headers=tenant_header(hanbit))
    assert reply.status_code == 200
    assert reply.json() == {"channels": [{"id": "C0001", "name": "general"}]}
    writer = manager(hanbit, "lee", "slack.manage")
    assert writer.get(CHANNELS, headers=tenant_header(hanbit)).status_code == 403
    from django.test import Client

    assert Client().get(CHANNELS, headers=tenant_header(hanbit)).status_code == 401
    # 다른 테넌트의 머리로는 열리지 않는다(그 테넌트의 멤버가 아니다)
    assert reader.get(CHANNELS, headers=tenant_header(dasom)).status_code in (401, 403, 404)
    connected = manager(dasom, "park", "slack.read")
    gone = connected.get(CHANNELS, headers=tenant_header(dasom))
    assert gone.status_code == 404 and gone.json()["error"] == "slack_not_connected"


def test_a_failing_slack_answers_through_the_error_contract(
    space: Workspace, recorder: Recorder, hanbit: Tenant
) -> None:
    space.fake.fail.append(Transient("ratelimited"))
    reply = manager(hanbit, "kim", "slack.read").get(CHANNELS, headers=tenant_header(hanbit))
    assert reply.status_code == 503 and reply.json()["error"] == "unavailable"
