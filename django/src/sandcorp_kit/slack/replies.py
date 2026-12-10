"""본인에게만 보이는 답(`chat.postEphemeral`) — spec/modules/slack.md 「받기」·「사람 잇기」.

보이는 글은 거부 까닭을 계정 유무로 가르지 않는다: `guest` 만 따로, `wrong_team`·`no_member`·
`ambiguous` 는 같은 글 하나다(메일이 이 테넌트에 있는지·몇 명인지 새지 않는다). 글을 못 올려도
(채널·사용자 오류·일시 오류) 이미 끝난 일을 되돌리거나 다시 하지 않는다 — 처리기를 한 번 더 부르게
되므로 Outbox 재시도로 올리지 않고 운영 로그에만 남긴다(`KitError` 의 갈래 이름만, 글·토큰 없음).
"""

from __future__ import annotations

import logging
from collections.abc import Mapping

from sandcorp_kit.core.errors import KitError
from sandcorp_kit.slack import linking
from sandcorp_kit.slack.client import SlackClient
from sandcorp_kit.slack.models import SlackInstallation
from sandcorp_kit.slack.payload import field

ops_log = logging.getLogger("sandcorp_kit.ops")

NO_ACCOUNT = "연결된 계정이 없습니다."
GUEST = "게스트 계정으로는 이 단추를 쓸 수 없습니다."
STALE = "오래된 카드입니다. 웹에서 여세요."
FAILED = "처리하지 못했습니다."
_MAX_LENGTH = 300  # 앱 처리기가 올린 글이 길어도 이만큼만


def denial_text(reason: str) -> str:
    """사람 잇기 거부 `reason` 에 보여 줄 글 — `guest` 만 다르다."""
    return GUEST if reason == linking.GUEST else NO_ACCOUNT


def refusal_text(error: Exception) -> str:
    """앱 처리기가 올린 거부(`NotPermitted`·`Rejected`·`Conflict`)의 글. 비면 기본 글."""
    return str(error).strip()[:_MAX_LENGTH] or FAILED


def tell(installation: SlackInstallation, payload: Mapping[str, object], text: str) -> None:
    """눌린 채널에서 누른 사람에게만 `text` 를 보인다. 실패는 삼킨다(위 설명)."""
    channel, user = field(payload, "channel", "id"), field(payload, "user", "id")
    try:
        SlackClient(installation).post_ephemeral(channel, user, text)
    except KitError as error:
        ops_log.warning("Slack 본인 답을 올리지 못했다 reason=%s", type(error).__name__)
