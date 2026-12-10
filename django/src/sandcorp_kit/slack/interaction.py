"""`slack.interaction` 처리(spec/modules/slack.md 「받기」 처리기) — 테넌트 문맥 안에서 불린다.

① 사람 잇기 ② `(설치, channel.id, ts)` 로 `SlackCard` 찾기(단추 `value` 는 믿지 않는다)
③ 오래된 카드 안내 ④ `action_id` 접두사로 처리기 찾기 ⑤ 처리기 호출 ⑥ 감사 `slack.action` 과
카드 다시 그리기. 거부는 처리기를 부르지 않고, 사람 잇기·오래된 카드는 누른 사람에게만 보이는 글
(`replies`)을 남긴다 — 사람 잇기 거부는 보안 기록 `slack.link_denied` 도 쓴다.
"""

from __future__ import annotations

from collections.abc import Mapping

from django.db import transaction
from django.db.models import F

from sandcorp_kit.audit.context import audit_context
from sandcorp_kit.audit.record import record_change
from sandcorp_kit.audit.security import record_security
from sandcorp_kit.core import outbox
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import current_tenant
from sandcorp_kit.core.errors import Conflict, NotFound, NotPermitted, Rejected
from sandcorp_kit.core.scoped import get_scoped
from sandcorp_kit.slack import cards, conf, linking, replies, service
from sandcorp_kit.slack.cards import CardAction
from sandcorp_kit.slack.client import AUTH_INVALID_CODE
from sandcorp_kit.slack.models import SlackCard
from sandcorp_kit.slack.payload import field

TOPIC_DRAW = "slack.card.draw"
ACTION_LINK_DENIED = "slack.link_denied"
ACTION_UNKNOWN_CARD = "slack.unknown_card"
ACTION_UNKNOWN_ACTION = "slack.unknown_action"
AUDIT_ACTION = "slack.action"


def process(payload: Mapping[str, object]) -> None:
    tenant = current_tenant()
    team_id = field(payload, "team_id")
    installation = service.find_connected(team_id)
    if installation is None or installation.tenant_id != tenant.pk:
        raise NotFound("연결된 설치 줄이 없다")

    try:
        linked = linking.link(
            installation, field(payload, "user", "id"), field(payload, "user", "team_id")
        )
    except linking.LinkDenied as denied:
        record_security(ACTION_LINK_DENIED, denied.reason, tenant_id=tenant.pk)
        replies.tell(installation, payload, replies.denial_text(denied.reason))
        return

    card = SlackCard.objects.filter(
        installation=installation,
        channel=field(payload, "channel", "id"),
        ts=field(payload, "message", "ts"),
    ).first()
    if card is None:
        record_security(ACTION_UNKNOWN_CARD, "no_card", tenant_id=tenant.pk)
        return

    if card.posted_at is not None and now() - card.posted_at > conf.stale_after():
        replies.tell(installation, payload, replies.text("STALE"))
        return

    prefix, _, action = field(payload, "action_id").partition(":")
    kind = cards.kind_for_prefix(prefix)
    if kind is None or kind.name != card.target_kind or not action:
        record_security(ACTION_UNKNOWN_ACTION, "no_handler", tenant_id=tenant.pk)
        return

    with audit_context(linked.principal):  # 처리기가 남기는 감사도 이어 준 사람의 것이다
        try:
            # 처리기·감사·다시 그리기 줄 쌓기는 한 트랜잭션이다 — 거부로 끝나면 쓰다 만 것을
            # 되돌리고, 뒤 단계가 예상 밖 예외로 실패하면 DB 효과·Outbox 줄이 함께 되돌아가 재시도가
            # 두 번 내지 않는다. 외부 호출(Slack·HTTP)은 되돌리지 못한다 — `handle` 은 DB 만 쓰고
            # 외부 효과는 Outbox 줄로 쌓는다(그리기는 `slack.card.draw` 줄이 커밋 뒤 한다).
            with transaction.atomic():
                returned = kind.handle(
                    CardAction(
                        tenant=tenant,
                        membership=linked.membership,
                        principal=linked.principal,
                        target_kind=card.target_kind,
                        target_id=card.target_id,
                        action=action,
                    )
                )
                result = cards.as_result(returned)
                unchanged = cards.is_unchanged(returned)  # 명시한 것만 — 옛 `None` 은 다시 그린다
                record_change(
                    AUDIT_ACTION,
                    target_type="slack_card",
                    target_id=card.pk,
                    changes={},
                    meta={
                        "kind": card.target_kind,
                        "action": action,
                        # 바뀐 것 없음이면 카드의 지금 상태
                        "state": card.last_state if unchanged else result.state,
                    },
                )
                if not unchanged:  # `UNCHANGED` 를 명시했을 때만 `chat.update` 를 내지 않는다
                    redraw(card)
                if result.reply:  # 본인 답은 처리기와 한 트랜잭션의 Outbox 줄(`handle` 계약)
                    replies.queue(
                        installation, payload, result.reply, trigger=field(payload, "trigger_id")
                    )
        except (NotPermitted, Rejected, Conflict) as refused:
            # 앱이 거부했다 — 그 글은 누른 사람에게만 보인다. `Transient` 만 재시도한다.
            if refused.code == AUTH_INVALID_CODE:
                # 처리기 안의 Slack 호출이 토큰 무효를 만났다 — 위 savepoint 가 그 표시도 되돌렸으니
                # 여기서 다시 표시한다(이미 무효면 조건부 전이가 0행). 올릴 글이 없다.
                service.mark_invalid(installation, service.REASON_INVALID_AUTH)
                return
            replies.tell(installation, payload, replies.refusal_text(refused))
            return


def redraw(card: SlackCard) -> None:
    """`draw_seq` 를 올리고 Outbox `slack.card.draw`(키 `<card id>:<seq>`)를 쌓는다(한 트랜잭션)."""
    with transaction.atomic():
        SlackCard.objects.filter(pk=card.pk).update(draw_seq=F("draw_seq") + 1)
        seq = get_scoped(SlackCard, card.pk).draw_seq
        outbox.enqueue(
            TOPIC_DRAW, {"card_id": card.pk, "seq": seq}, idempotency_key=f"{card.pk}:{seq}"
        )
