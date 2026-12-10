"""`slack.interaction`·`slack.card.draw` 처리 — 사람 잇기·카드 찾기·처리기·다시 그리기."""

from __future__ import annotations

import pytest

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.core import worker
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import NotFound, Transient
from sandcorp_kit.core.models import Membership, Outbox, Tenant
from sandcorp_kit.slack import drawing, fake, interaction
from sandcorp_kit.slack.models import SlackCard, SlackInstallation
from tests.people import member
from tests.slack_helpers import (
    EMAIL,
    SECRET,
    TOKEN,
    Recorder,
    Workspace,
    block_actions,
    connect,
    form_body,
    post,
    signed,
    teacher,
)


def _click(**kw: str) -> None:
    body = form_body(block_actions(**kw))
    assert post(body, signed(body)).status_code == 200


def _security(action: str) -> list[object]:
    return [e.meta["reason"] for e in AuditEvent.objects.filter(action=action)]


def _card(space: Workspace) -> SlackCard:
    with with_tenant(space.tenant):
        return SlackCard.objects.get(pk=space.card.pk)


def test_a_click_reaches_the_handler_as_the_linked_member_then_the_card_is_redrawn(
    space: Workspace, recorder: Recorder
) -> None:
    _click()
    assert worker.run_once("w").done == 1  # slack.interaction → 처리기
    (ctx,) = recorder.actions
    assert (ctx.action, ctx.target_kind, ctx.target_id) == ("approve", "demo", "order-1")
    assert ctx.tenant == space.tenant and ctx.membership.user.email == EMAIL
    assert (ctx.principal.iss, ctx.principal.kind, ctx.principal.via) == (
        "kit:slack",
        "user",
        "api",
    )
    assert ctx.principal.tenant_id == space.tenant.pk
    assert ctx.principal.membership_id == ctx.membership.pk
    assert not [c for c in fake.CALLS if c[0] == "chat.update"]

    assert worker.run_once("w").done == 1  # slack.card.draw → chat.update
    assert [c for c in fake.CALLS if c[0] == "chat.update"] == [
        ("chat.update", "C0001", space.card.ts)
    ]
    card = _card(space)
    assert (card.last_state, card.draw_seq, card.drawn_seq) == ("approved", 1, 1)
    message = space.fake.messages[("C0001", space.card.ts or "")]
    assert message.text == "주문 order-1: 승인됨" and message.updates == 1
    (event,) = AuditEvent.objects.filter(action="slack.action")
    assert event.meta == {"kind": "demo", "action": "approve", "state": "approved"}
    assert event.actor_sub == str(ctx.membership.user_id)


def test_the_email_match_ignores_case(space: Workspace, recorder: Recorder) -> None:
    fake.add_user(space.fake, "U0001", email=EMAIL.upper())
    _click()
    worker.run_once("w")
    assert len(recorder.actions) == 1


@pytest.mark.parametrize(
    ("setup", "reason"),
    [
        ("restricted", "guest"),
        ("ultra", "guest"),
        ("deleted", "guest"),
        ("bot", "guest"),
        ("no_email", "no_member"),
        ("stranger", "no_member"),
        ("inactive", "no_member"),
        ("other_tenant_only", "no_member"),
        ("twins", "ambiguous"),
    ],
)
def test_a_person_who_cannot_be_linked_never_reaches_the_handler(
    space: Workspace, recorder: Recorder, hanbit: Tenant, dasom: Tenant, setup: str, reason: str
) -> None:
    flags: dict[str, dict[str, object]] = {
        "restricted": {"restricted": True},
        "ultra": {"ultra_restricted": True},
        "deleted": {"deleted": True},
        "bot": {"bot": True},
        "no_email": {"email": None},
        "stranger": {"email": "nobody@school.test"},
    }
    if setup in flags:
        fake.add_user(space.fake, "U0001", **{"email": EMAIL, **flags[setup]})  # type: ignore[arg-type]
    elif setup == "inactive":
        Membership.objects.update(status="suspended")
    elif setup == "other_tenant_only":
        Membership.objects.all().delete()
        teacher(dasom, EMAIL)
    elif setup == "twins":
        from django.contrib.auth.models import User

        twin = User.objects.create(username="twin", email=EMAIL.upper())
        Membership.objects.create(tenant=hanbit, user=twin, status="active")
    _click()
    assert worker.run_once("w").done == 1
    assert recorder.actions == [] and _security("slack.link_denied") == [reason]
    assert not Outbox.objects.filter(topic="slack.card.draw").exists()
    assert not [c for c in fake.CALLS if c[0] == "chat.update"]


def test_a_user_of_another_workspace_is_not_linked(space: Workspace, recorder: Recorder) -> None:
    _click(user_team="T7777")  # 공유 채널 등 — 이 team 사람이 아니다
    worker.run_once("w")
    assert recorder.actions == [] and _security("slack.link_denied") == ["wrong_team"]


def test_a_click_on_an_unknown_card_or_action_is_refused(
    space: Workspace, recorder: Recorder
) -> None:
    _click(ts="1700000000.999999", trigger="t-card")
    _click(action_id="other:approve", trigger="t-prefix")
    _click(action_id="demo:", trigger="t-empty")
    _click(action_id="approve", trigger="t-bare")
    worker.run_once("w")
    assert recorder.actions == []
    assert _security("slack.unknown_card") == ["no_card"]
    assert _security("slack.unknown_action") == ["no_handler"] * 3


def test_a_card_of_another_kind_does_not_take_this_prefix(
    space: Workspace, recorder: Recorder
) -> None:
    with with_tenant(space.tenant):
        SlackCard.objects.filter(pk=space.card.pk).update(target_kind="invoice")
    _click()
    worker.run_once("w")
    assert recorder.actions == [] and _security("slack.unknown_action") == ["no_handler"]


def test_the_processor_refuses_a_row_whose_team_belongs_to_another_tenant(
    space: Workspace, dasom: Tenant
) -> None:
    payload = {"team_id": "T0001", "user": {"id": "U0001", "team_id": "T0001"}}
    with with_tenant(dasom), pytest.raises(NotFound):
        interaction.process(payload)


def test_such_a_row_ends_dead_in_the_worker(
    space: Workspace, dasom: Tenant, recorder: Recorder
) -> None:
    from sandcorp_kit.core import outbox

    outbox.enqueue(
        "slack.interaction",
        {"team_id": "T0001", "user": {"id": "U0001", "team_id": "T0001"}},
        idempotency_key="slack:T0001:forged",
        tenant=dasom,
    )
    assert worker.run_once("w").dead == 1 and recorder.actions == []


def test_an_old_draw_does_not_overwrite_a_newer_one(space: Workspace, recorder: Recorder) -> None:
    with with_tenant(space.tenant):
        SlackCard.objects.filter(pk=space.card.pk).update(draw_seq=3, drawn_seq=2)
        drawing.draw({"card_id": space.card.pk, "seq": 1})
        assert recorder.drawn == 0 and not fake.CALLS[1:]
        drawing.draw({"card_id": space.card.pk, "seq": 3})
    assert recorder.drawn == 1
    card = _card(space)
    assert (card.drawn_seq, card.last_state) == (3, "approved")


def test_redraw_rows_are_one_per_sequence(space: Workspace, recorder: Recorder) -> None:
    with with_tenant(space.tenant):
        interaction.redraw(space.card)
        interaction.redraw(space.card)
    keys = sorted(
        Outbox.objects.filter(topic="slack.card.draw").values_list("idempotency_key", flat=True)
    )
    assert keys == [f"{space.card.pk}:1", f"{space.card.pk}:2"]


def test_a_failed_update_is_retried_and_the_state_is_written_only_on_success(
    space: Workspace, recorder: Recorder
) -> None:
    _click()
    worker.run_once("w")
    space.fake.fail.append(Transient("ratelimited"))
    assert worker.run_once("w").retried == 1
    assert _card(space).last_state == "pending"
    Outbox.objects.filter(topic="slack.card.draw").update(due_at=space.card.posted_at)
    assert worker.run_once("w").done == 1
    assert _card(space).last_state == "approved"


def test_the_bot_token_is_sealed_and_never_logged(space: Workspace, recorder: Recorder) -> None:
    from django.db import connection

    _click()
    worker.run_once("w")
    worker.run_once("w")
    with connection.cursor() as cursor:
        cursor.execute("select bot_token from kit_slack_slackinstallation")
        (raw,) = cursor.fetchone()
    assert TOKEN not in raw and raw.startswith("enc1:")
    loaded = SlackInstallation.objects.get(pk=space.installation.pk)
    assert loaded.secret == TOKEN and TOKEN not in f"{loaded!r} {loaded}"
    dumped = repr(list(AuditEvent.objects.values("action", "meta", "changes", "target_id")))
    dumped += repr(list(Outbox.objects.values("payload", "last_error")))
    assert TOKEN not in dumped and SECRET not in dumped


def test_two_tenants_do_not_see_each_others_cards(
    space: Workspace, dasom: Tenant, recorder: Recorder
) -> None:
    other = connect(dasom, team="T0002", token="xoxb-fake-token-2")
    member(dasom, "x")
    with with_tenant(dasom):
        assert not SlackCard.objects.filter(pk=space.card.pk).exists()
        assert SlackCard.objects.filter(pk=other.card.pk).exists()


def test_a_failure_after_the_handler_never_runs_the_app_effect_twice(
    space: Workspace, recorder: Recorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    """처리기 뒤(감사·그리기 줄 쌓기)에서 예상 밖 예외가 나도 재시도가 효과를 두 번 내지 않는다."""
    from sandcorp_kit.audit.record import record_change
    from sandcorp_kit.slack.cards import CARD_KINDS, CardAction, CardKind

    def handle(ctx: CardAction) -> str:
        record_change("demo.effect", target_type="demo", target_id=ctx.target_id, changes={})
        return "approved"

    real = interaction.redraw
    boom = {"left": 1}

    def flaky(card: SlackCard) -> None:
        if boom["left"]:
            boom["left"] -= 1
            raise RuntimeError("db hiccup")
        real(card)

    monkeypatch.setattr(interaction, "redraw", flaky)
    with CARD_KINDS.override({"demo": CardKind("demo", "demo", handle, recorder.render)}):
        _click()
        assert worker.run_once("w").retried == 1
        Outbox.objects.filter(topic="slack.interaction").update(due_at=space.card.posted_at)
        assert worker.run_once("w").done == 1
        assert worker.run_once("w").done == 1  # slack.card.draw
    assert AuditEvent.objects.filter(action="demo.effect").count() == 1
    assert AuditEvent.objects.filter(action="slack.action").count() == 1
    assert _card(space).last_state == "approved"


def test_a_slow_older_draw_does_not_overwrite_a_newer_picture(
    space: Workspace, recorder: Recorder
) -> None:
    """seq1 이 그리는 도중 seq2 가 끝나도(두 워커 경합) 늦은 옛 그림이 새 그림을 덮지 않는다."""
    from sandcorp_kit.slack.cards import CARD_KINDS, CardKind, CardView

    nested = {"on": True}

    def render(tenant: Tenant, target_id: str) -> CardView:
        if nested["on"]:  # seq1 의 그리기 준비 도중, 다른 워커가 seq2 를 끝낸다
            nested["on"] = False
            recorder.states[target_id] = "newer"
            drawing.draw({"card_id": space.card.pk, "seq": 2})
            return CardView("older", "옛 그림")
        return recorder.render(tenant, target_id)

    kind = CardKind("demo", "demo", recorder.handle, render)
    with CARD_KINDS.override({"demo": kind}), with_tenant(space.tenant):
        SlackCard.objects.filter(pk=space.card.pk).update(draw_seq=2)
        drawing.draw({"card_id": space.card.pk, "seq": 1})
    message = space.fake.messages[("C0001", space.card.ts or "")]
    assert message.text == "주문 order-1: newer" and message.updates == 1
    card = _card(space)
    assert (card.drawn_seq, card.last_state) == (2, "newer")
