"""본인에게만 보이는 답(`chat.postEphemeral`) — spec/modules/slack.md 「받기」·「사람 잇기」.

보이는 글은 거부 까닭을 계정 유무로 가르지 않는다: `guest` 만 따로, `wrong_team`·`no_member`·
`ambiguous` 는 같은 글 하나다(메일이 이 테넌트에 있는지·몇 명인지 새지 않는다). 글을 못 올려도
(채널·사용자 오류·일시 오류) 이미 끝난 일을 되돌리거나 다시 하지 않는다 — 처리기를 한 번 더 부르게
되므로 Outbox 재시도로 올리지 않고 운영 로그에만 남긴다(`KitError` 의 갈래 이름만, 글·토큰 없음).
"""

from __future__ import annotations

import logging
from collections.abc import Mapping

from sandcorp_kit.core import outbox
from sandcorp_kit.core.errors import KitError, NotFound
from sandcorp_kit.slack import client, conf, linking, service
from sandcorp_kit.slack.client import SlackClient
from sandcorp_kit.slack.models import SlackInstallation
from sandcorp_kit.slack.payload import field

ops_log = logging.getLogger("sandcorp_kit.ops")

NO_ACCOUNT = "연결된 계정이 없습니다."
GUEST = "게스트 계정으로는 이 단추를 쓸 수 없습니다."
STALE = "오래된 카드입니다. 웹에서 여세요."
FAILED = "처리하지 못했습니다."
DISCONNECTED = "연결이 끊겼습니다. 웹에서 Slack 을 다시 연결해 주세요."
_MAX_LENGTH = 300  # 앱 처리기가 올린 글이 길어도 이만큼만
_REPLY_MAX_LENGTH = 3000  # 처리기가 돌려준 본인 답 — Slack 글자 한도 안쪽의 안전선

TOPIC_REPLY = "slack.reply"


def text(key: str) -> str:
    """kit 가 내는 사람용 글 — 앱이 `SLACK["TEXTS"][key]` 로 바꾸지 않았으면 위 기본 글."""
    defaults = {
        "NO_ACCOUNT": NO_ACCOUNT,
        "GUEST": GUEST,
        "STALE": STALE,
        "FAILED": FAILED,
        "DISCONNECTED": DISCONNECTED,
    }
    chosen = conf.texts().get(key)
    return chosen if isinstance(chosen, str) and chosen.strip() else defaults[key]


def denial_text(reason: str) -> str:
    """사람 잇기 거부 `reason` 에 보여 줄 글 — `guest` 만 다르다."""
    return text("GUEST" if reason == linking.GUEST else "NO_ACCOUNT")


def refusal_text(error: Exception) -> str:
    """앱 처리기가 올린 거부(`NotPermitted`·`Rejected`·`Conflict`)의 글. 비면 기본 글."""
    return str(error).strip()[:_MAX_LENGTH] or text("FAILED")


def tell(installation: SlackInstallation, payload: Mapping[str, object], text: str) -> None:
    """눌린 채널에서 누른 사람에게만 `text` 를 보인다. 실패는 삼킨다(위 설명)."""
    channel, user = field(payload, "channel", "id"), field(payload, "user", "id")
    try:
        SlackClient(installation).post_ephemeral(channel, user, text)
    except KitError as error:
        ops_log.warning("Slack 본인 답을 올리지 못했다 reason=%s", type(error).__name__)


def queue(
    installation: SlackInstallation, payload: Mapping[str, object], message: str, *, trigger: str
) -> None:
    """본인 답을 Outbox `slack.reply` 줄로 쌓는다 — 호출자 트랜잭션에서(롤백되면 줄도 없다).

    `payload` 는 눌림(`slack.interaction` 줄 또는 받은 `block_actions`)에서 `team_id`·누른 사람·
    채널·`response_url` 을 읽는다. 키는 `slack:<team_id>:<trigger_id>` — 같은 눌림에 답 하나."""
    team_id = field(payload, "team_id") or installation.team_id
    outbox.enqueue(
        TOPIC_REPLY,
        {
            "team_id": team_id,
            "channel": {"id": field(payload, "channel", "id")},
            "user": {"id": field(payload, "user", "id")},
            "response_url": field(payload, "response_url"),
            "text": message[:_REPLY_MAX_LENGTH],
        },
        idempotency_key=f"slack:{team_id}:{trigger}",
        tenant=installation.tenant,
    )


def deliver(payload: Mapping[str, object]) -> None:
    """`slack.reply` 처리 — `response_url` 로(토큰 없이), 없으면 연결된 설치의 `chat.postEphemeral`.

    오류는 Outbox 갈래로 올라간다(`Transient` 는 재시도, 그 밖은 dead)."""
    message = field(payload, "text")
    url = field(payload, "response_url")
    if url:
        client.respond(url, message)
        return
    installation = service.find_connected(field(payload, "team_id"))
    if installation is None:
        raise NotFound("연결된 설치 줄이 없다", code="slack_not_connected")
    SlackClient(installation).post_ephemeral(
        field(payload, "channel", "id"), field(payload, "user", "id"), message
    )
