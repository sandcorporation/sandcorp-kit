"""slack 의 Outbox 처리기(M0.2 Outbox) — topic `slack.interaction`·`slack.card.draw`."""

from __future__ import annotations

import logging

from sandcorp_kit.core.models import Outbox
from sandcorp_kit.core.outbox import Seen
from sandcorp_kit.slack import drawing, interaction, posting

TOPIC_INTERACTION = "slack.interaction"
TOPIC_DRAW = interaction.TOPIC_DRAW
TOPIC_POST = posting.TOPIC_POST

ops_log = logging.getLogger("sandcorp_kit.ops")


class InteractionHandler:
    def send(self, row: Outbox) -> None:
        interaction.process(row.payload)

    def lookup(self, row: Outbox) -> Seen:
        # 앱 처리기가 이미 돌았는지 알 흔적이 없다 — 사람이 확인한다.
        return Seen.UNKNOWN

    def failed(self, row: Outbox, error: str) -> None:
        ops_log.warning("Slack 단추 처리를 포기했다 key=%s", row.idempotency_key)


class DrawHandler:
    def send(self, row: Outbox) -> None:
        drawing.draw(row.payload)

    def lookup(self, row: Outbox) -> Seen:
        return Seen.NOT_FOUND  # `chat.update` 는 같은 그림을 다시 보내도 같다

    def failed(self, row: Outbox, error: str) -> None:
        ops_log.warning("Slack 카드 다시 그리기를 포기했다 key=%s", row.idempotency_key)


class PostHandler:
    def send(self, row: Outbox) -> None:
        posting.post(row.payload)

    def lookup(self, row: Outbox) -> Seen:
        # Slack 에 멱등 키가 없다 — 우리 쪽 줄에 `ts` 가 있으면 올랐고, 없으면 다시 올린다.
        return Seen.DONE if posting.posted(str(row.payload.get("card_id", ""))) else Seen.NOT_FOUND

    def failed(self, row: Outbox, error: str) -> None:
        # 오류 글은 Slack 이 정한 짧은 낱말(`channel_not_found` 등)이라 비밀이 없다.
        ops_log.warning("Slack 카드 게시를 포기했다 key=%s error=%s", row.idempotency_key, error)
