"""`SlackClient` — Slack API 를 부르는 **한 곳**(spec/modules/slack.md 「토큰 무효·앱 제거」).

설치 줄 하나의 봇 토큰으로 `slack.api` 어댑터를 부른다. 토큰은 인자로만 어댑터에 넘기고 어디에도
남기지 않는다. 어댑터가 올린 오류는 그대로 올린다(토큰 무효 표시는 뒤 티켓).
"""

from __future__ import annotations

from sandcorp_kit.slack import slots
from sandcorp_kit.slack.api import Blocks, PostedMessage, SlackUser
from sandcorp_kit.slack.models import SlackInstallation


class SlackClient:
    def __init__(self, installation: SlackInstallation) -> None:
        self.installation = installation

    def post_message(self, channel: str, text: str, blocks: Blocks = ()) -> PostedMessage:
        return slots.api.resolve().post_message(self.installation.secret, channel, text, blocks)

    def update_message(self, channel: str, ts: str, text: str, blocks: Blocks = ()) -> None:
        slots.api.resolve().update_message(self.installation.secret, channel, ts, text, blocks)

    def users_info(self, user: str) -> SlackUser:
        return slots.api.resolve().users_info(self.installation.secret, user)
