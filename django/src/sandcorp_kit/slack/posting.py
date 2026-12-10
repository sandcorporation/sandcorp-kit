"""카드 보내기·다시 그리기·채널 목록(spec/modules/slack.md 「처리기 등록·카드」).

`post_card` 는 호출자 트랜잭션에 `SlackCard` 줄과 Outbox `slack.card.post`
(키 `slack.post:<card id>`)를 함께 쓴다. 게시는 워커가 그때의 `render` 로 `chat.postMessage` 한 뒤
`ts`·`posted_at` 을 쓴다. `Transient` 는 Outbox 재시도(8번째 `dead`), `channel_not_found`·
`not_in_channel` 같은 `Rejected` 는 곧바로 `dead` 다. 모두 연결된 설치 하나로 한다 — 없으면
`slack_not_connected`.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from django.core.exceptions import ImproperlyConfigured
from django.db import transaction

from sandcorp_kit.core import outbox
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import current_tenant
from sandcorp_kit.core.errors import NotFound, Rejected
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.perm.check import require
from sandcorp_kit.slack import interaction, service
from sandcorp_kit.slack.api import SlackChannel
from sandcorp_kit.slack.cards import CARD_KINDS
from sandcorp_kit.slack.client import SlackClient
from sandcorp_kit.slack.models import SlackCard

TOPIC_POST = "slack.card.post"


def post_key(card_id: str) -> str:
    return f"slack.post:{card_id}"


def post_card(principal: Principal, kind: str, target_id: str, channel: str) -> SlackCard:
    """카드 줄과 게시 Outbox 한 줄을 쓴다(호출자 트랜잭션). 스코프 검사는 앱 몫이다."""
    service.same_tenant(principal)
    if CARD_KINDS.get(kind) is None:
        raise ImproperlyConfigured(f"등록하지 않은 카드 종류: {kind}")
    if not channel:
        raise Rejected("채널이 비었다", code="slack_channel")
    installation = service.connected_installation()
    with transaction.atomic():
        card = SlackCard.objects.create(
            tenant=current_tenant(),
            installation=installation,
            target_kind=kind,
            target_id=target_id,
            channel=channel,
        )
        outbox.enqueue(TOPIC_POST, {"card_id": card.pk}, idempotency_key=post_key(card.pk))
    return card


def redraw(kind: str, target_id: str) -> int:
    """이 대상의 카드를 지금 상태로 다시 그리게 한다 — 그린 카드 수. 상태가 바뀌면 앱이 부른다."""
    installation = service.connected_installation()
    found = list(
        SlackCard.objects.filter(installation=installation, target_kind=kind, target_id=target_id)
    )
    for card in found:
        interaction.redraw(card)
    return len(found)


def refresh_channels(principal: Principal) -> Sequence[SlackChannel]:
    """봇이 든 공개 채널을 Slack 에서 끝까지 읽는다(스코프 `slack.read`) — 저장하지 않는다."""
    require(principal, service.SCOPE_READ)
    service.same_tenant(principal)
    return SlackClient(service.connected_installation()).bot_channels()


def post(payload: Mapping[str, object]) -> None:
    """`slack.card.post` 처리 — 그때의 상태로 올리고 `ts`·`posted_at`·`last_state` 를 쓴다."""
    card = (
        SlackCard.objects.select_related("installation")
        .filter(pk=str(payload.get("card_id", "")))
        .first()
    )
    if card is None:
        raise NotFound("카드 줄이 없다")
    if card.ts is not None:
        return  # 이미 올랐다(재조회가 놓친 재시도) — 두 번 올리지 않는다
    kind = CARD_KINDS.get(card.target_kind)
    if kind is None:
        raise ImproperlyConfigured(f"등록하지 않은 카드 종류: {card.target_kind}")
    service.require_connected(card.installation)
    view = kind.render(current_tenant(), card.target_id)
    posted = SlackClient(card.installation).post_message(card.channel, view.text, view.blocks)
    SlackCard.objects.filter(pk=card.pk, ts__isnull=True).update(
        channel=posted.channel, ts=posted.ts, posted_at=now(), last_state=view.state
    )


def posted(card_id: str) -> bool:
    return SlackCard.objects.filter(pk=card_id, ts__isnull=False).exists()
