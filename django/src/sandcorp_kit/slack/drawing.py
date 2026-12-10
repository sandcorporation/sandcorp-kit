"""`slack.card.draw` 처리(spec/modules/slack.md 「다시 그리기」) — 늘 **그때의** 상태로 그린다.

처리 때 `seq < drawn_seq` 면 건너뛰고(옛 재시도가 새 그림을 덮지 않는다), 아니면 등록한 `render` 로
`chat.update` 하고 `drawn_seq`·`last_state` 를 쓴다.
"""

from __future__ import annotations

from collections.abc import Mapping

from django.core.exceptions import ImproperlyConfigured

from sandcorp_kit.core.context import current_tenant
from sandcorp_kit.core.errors import NotFound, Rejected, Transient
from sandcorp_kit.slack import service
from sandcorp_kit.slack.cards import CARD_KINDS
from sandcorp_kit.slack.client import SlackClient
from sandcorp_kit.slack.models import SlackCard


def draw(payload: Mapping[str, object]) -> None:
    card = (
        SlackCard.objects.select_related("installation")
        .filter(pk=str(payload.get("card_id", "")))
        .first()
    )
    if card is None:
        raise NotFound("카드 줄이 없다")
    seq = payload.get("seq")
    if not isinstance(seq, int):
        raise Rejected("다시 그리기 순번이 없다")
    if seq < card.drawn_seq:
        return
    kind = CARD_KINDS.get(card.target_kind)
    if kind is None:
        raise ImproperlyConfigured(f"등록하지 않은 카드 종류: {card.target_kind}")
    if card.ts is None:
        # 아직 올리는 중이다 — 올린 뒤에 그린다(게시 줄이 dead 면 이 줄도 끝내 dead)
        raise Transient("게시 전 카드다")
    service.require_connected(card.installation)
    view = kind.render(current_tenant(), card.target_id)
    SlackClient(card.installation).update_message(card.channel, card.ts, view.text, view.blocks)
    SlackCard.objects.filter(pk=card.pk, drawn_seq__lt=seq).update(
        drawn_seq=seq, last_state=view.state
    )
