"""`slack.card.draw` 처리(spec/modules/slack.md 「다시 그리기」) — 늘 **그때의** 상태로 그린다.

처리 때 `seq < drawn_seq` 면 건너뛰고(옛 재시도가 새 그림을 덮지 않는다 — 그리기 직전에 카드 줄을
잠그고 한 번 더 본다), 아니면 등록한 `render` 로
`chat.update` 하고 `drawn_seq`·`last_state` 를 쓴다.
"""

from __future__ import annotations

from collections.abc import Mapping

from django.core.exceptions import ImproperlyConfigured
from django.db import transaction

from sandcorp_kit.core.context import current_tenant
from sandcorp_kit.core.errors import NotFound, NotPermitted, Rejected, Transient
from sandcorp_kit.core.scoped import get_scoped
from sandcorp_kit.slack import service
from sandcorp_kit.slack.cards import CARD_KINDS, CardView
from sandcorp_kit.slack.client import AUTH_INVALID_CODE, SlackClient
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
    if card.ts is None and card.expired_at is not None:
        return  # 만료로 버린 알림 — 그릴 카드가 없다
    if card.ts is None:
        # 아직 올리는 중이다 — 올린 뒤에 그린다(게시 줄이 dead 면 이 줄도 끝내 dead)
        raise Transient("게시 전 카드다")
    service.require_connected(card.installation)
    view = kind.render(current_tenant(), card.target_id)
    try:
        _update(card, seq, view)
    except NotPermitted as error:
        if error.code == AUTH_INVALID_CODE:
            # 줄 잠금 트랜잭션이 롤백되며 `SlackClient` 의 표시도 되돌렸다 — 여기서 다시 표시한다
            # (이미 무효면 조건부 전이가 0행).
            service.mark_invalid(card.installation, service.REASON_INVALID_AUTH)
        raise


def _update(card: SlackCard, seq: int, view: CardView) -> None:
    # 같은 카드의 다른 순번을 맡은 워커와 겹칠 수 있다 — 그리기 직전에 카드 줄을 잠그고 다시 읽어,
    # 그사이 더 새 그림이 끝났다면 늦은 옛 그림은 건너뛴다(`chat.update` 도 줄 잠금 안에서 한다).
    with transaction.atomic():
        fresh = get_scoped(SlackCard, card.pk, lock=True)
        if seq < fresh.drawn_seq:
            return
        SlackClient(card.installation).update_message(
            card.channel, card.ts or "", view.text, view.blocks
        )
        SlackCard.objects.filter(pk=card.pk, drawn_seq__lt=seq).update(
            drawn_seq=seq, last_state=view.state
        )
