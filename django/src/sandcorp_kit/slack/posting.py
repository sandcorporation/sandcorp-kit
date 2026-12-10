"""카드 보내기·다시 그리기·채널 목록(spec/modules/slack.md 「처리기 등록·카드」).

`post_card` 는 호출자 트랜잭션에 `SlackCard` 줄과 Outbox `slack.card.post`
(키 `slack.post:<card id>`)를 함께 쓴다. 게시는 워커가 그때의 `render` 로 `chat.postMessage` 한 뒤
`ts`·`posted_at` 을 쓴다. `Transient` 는 Outbox 재시도(8번째 `dead`), `channel_not_found`·
`not_in_channel` 같은 `Rejected` 는 곧바로 `dead` 다. 모두 연결된 설치 하나로 한다 — 없으면
`slack_not_connected`.

만료: `post_card` 가 쓴 줄에 `expires_at`(쓴 때 + `expires_after` 또는
`SLACK["CARD_EXPIRES_AFTER"]`, 둘 다 없으면 만료 없음)가 있으면 **보내기 직전**(재시도 포함)에
지금과 견줘, 지났으면 Slack 을 부르지 않고 카드 줄 `expired_at` 을 쓰고 감사 `slack.card_expired` 를
남긴 뒤 줄을 `done`·`last_error=card_expired` 로 끝낸다(dead 가 아니다).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta

from django.core.exceptions import ImproperlyConfigured
from django.db import transaction
from django.db.models import Q

from sandcorp_kit.audit.record import record_change
from sandcorp_kit.core import outbox
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import current_tenant
from sandcorp_kit.core.errors import NotFound, Rejected
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.perm.check import require
from sandcorp_kit.slack import conf, interaction, service
from sandcorp_kit.slack.api import SlackChannel
from sandcorp_kit.slack.cards import CARD_KINDS
from sandcorp_kit.slack.client import SlackClient
from sandcorp_kit.slack.models import SlackCard

TOPIC_POST = "slack.card.post"
AUDIT_CARD_EXPIRED = "slack.card_expired"
# `post` 가 돌려주는 표지와 줄에 남는 까닭 — 만료로 버렸다.
EXPIRED = "expired"
EXPIRED_REASON = "card_expired"


def post_key(card_id: str) -> str:
    return f"slack.post:{card_id}"


def post_card(
    principal: Principal,
    kind: str,
    target_id: str,
    channel: str,
    *,
    expires_after: timedelta | None = None,
) -> SlackCard:
    """카드 줄과 게시 Outbox 한 줄을 쓴다(호출자 트랜잭션). 스코프 검사는 앱 몫이다.

    `expires_after` — 이 알림이 쓴 때로부터 이만큼 지나도록 못 올랐으면 버린다(건별 값, 설정
    `CARD_EXPIRES_AFTER` 보다 앞선다). 둘 다 없으면 만료 없음."""
    if expires_after is not None and expires_after <= timedelta(0):
        raise ImproperlyConfigured("expires_after 는 0 보다 길어야 한다")
    service.same_tenant(principal)
    if CARD_KINDS.get(kind) is None:
        raise ImproperlyConfigured(f"등록하지 않은 카드 종류: {kind}")
    if not channel:
        raise Rejected("채널이 비었다", code="slack_channel")
    installation = service.connected_installation()
    lifetime = expires_after if expires_after is not None else conf.card_expires_after()
    payload: dict[str, object] = {}
    with transaction.atomic():
        card = SlackCard.objects.create(
            tenant=current_tenant(),
            installation=installation,
            target_kind=kind,
            target_id=target_id,
            channel=channel,
        )
        payload["card_id"] = card.pk
        if lifetime is not None:
            payload["expires_at"] = (now() + lifetime).isoformat()
        outbox.enqueue(TOPIC_POST, payload, idempotency_key=post_key(card.pk))
    return card


def redraw(kind: str, target_id: str) -> int:
    """이 대상의 카드를 지금 상태로 다시 그리게 한다 — 그린 카드 수. 상태가 바뀌면 앱이 부른다."""
    installation = service.connected_installation()
    found = list(
        SlackCard.objects.filter(
            installation=installation,
            target_kind=kind,
            target_id=target_id,
            expired_at__isnull=True,  # 만료로 버린 알림은 그릴 카드가 없다
        )
    )
    for card in found:
        interaction.redraw(card)
    return len(found)


def refresh_channels(principal: Principal) -> Sequence[SlackChannel]:
    """봇이 든 공개 채널을 Slack 에서 끝까지 읽는다(스코프 `slack.read`) — 저장하지 않는다."""
    require(principal, service.SCOPE_READ)
    service.same_tenant(principal)
    return SlackClient(service.connected_installation()).bot_channels()


def post(payload: Mapping[str, object]) -> str | None:
    """`slack.card.post` 처리 — 그때의 상태로 올리고 `ts`·`posted_at`·`last_state` 를 쓴다.

    만료가 지났으면 올리지 않고 `EXPIRED` 를 돌려준다(그 밖은 None)."""
    card = (
        SlackCard.objects.select_related("installation")
        .filter(pk=str(payload.get("card_id", "")))
        .first()
    )
    if card is None:
        raise NotFound("카드 줄이 없다")
    if card.ts is not None:
        return None  # 이미 올랐다(재조회가 놓친 재시도) — 두 번 올리지 않는다
    if card.expired_at is not None:
        return EXPIRED  # 이미 버렸다
    expires_at = _expires_at(payload)
    if expires_at is not None and now() >= expires_at:
        _expire(card, expires_at)  # 보내기 직전 판정 — 재시도 간격에 기대지 않는다
        return EXPIRED
    kind = CARD_KINDS.get(card.target_kind)
    if kind is None:
        raise ImproperlyConfigured(f"등록하지 않은 카드 종류: {card.target_kind}")
    service.require_connected(card.installation)
    view = kind.render(current_tenant(), card.target_id)
    posted = SlackClient(card.installation).post_message(card.channel, view.text, view.blocks)
    SlackCard.objects.filter(pk=card.pk, ts__isnull=True).update(
        channel=posted.channel, ts=posted.ts, posted_at=now(), last_state=view.state
    )
    return None


def _expires_at(payload: Mapping[str, object]) -> datetime | None:
    value = payload.get("expires_at")
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None  # 우리가 쓴 값이 아니다 — 만료 없음으로 본다


def _expire(card: SlackCard, expires_at: datetime) -> None:
    """만료로 버린다 — `expired_at` 을 한 번만 쓰고(이긴 쪽만 감사), Slack 은 부르지 않는다."""
    with transaction.atomic():
        won = SlackCard.objects.filter(pk=card.pk, ts__isnull=True, expired_at__isnull=True).update(
            expired_at=now()
        )
        if won:
            record_change(
                AUDIT_CARD_EXPIRED,
                target_type="slack_card",
                target_id=card.pk,
                changes={},
                meta={
                    "kind": card.target_kind,
                    "target_id": card.target_id,
                    "expires_at": expires_at.isoformat(),
                },
                tenant_id=card.tenant_id,
            )


def posted(card_id: str) -> bool:
    return SlackCard.objects.filter(pk=card_id, ts__isnull=False).exists()


def expired(card_id: str) -> bool:
    return SlackCard.objects.filter(pk=card_id, ts__isnull=True, expired_at__isnull=False).exists()


def settled(card_id: str) -> bool:
    """올랐거나 만료로 버렸다 — 어느 쪽이든 이 줄이 할 일은 끝났다."""
    return SlackCard.objects.filter(
        Q(ts__isnull=False) | Q(expired_at__isnull=False), pk=card_id
    ).exists()
