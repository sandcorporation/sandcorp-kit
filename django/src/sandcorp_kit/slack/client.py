"""`SlackClient` — Slack API 를 부르는 **한 곳**(spec/modules/slack.md 「토큰 무효·앱 제거」).

설치 줄 하나의 봇 토큰으로 `slack.api` 어댑터를 부른다. 토큰은 인자로만 어댑터에 넘기고 어디에도
남기지 않는다. 어댑터가 올린 오류는 그대로 올린다(토큰 무효 표시는 뒤 티켓).
"""

from __future__ import annotations

from collections.abc import Sequence

from sandcorp_kit.slack import slots
from sandcorp_kit.slack.api import Blocks, OAuthGrant, PostedMessage, SlackChannel, SlackUser
from sandcorp_kit.slack.models import SlackInstallation


def authorize_url(state: str, redirect_uri: str, scopes: Sequence[str]) -> str:
    """사용자를 보낼 Slack 승인 주소 — 설치 줄이 아직 없는 호출이라 클래스 밖 함수다."""
    return slots.api.resolve().authorize_url(state, redirect_uri, scopes)


def oauth_access(code: str, redirect_uri: str) -> OAuthGrant:
    """승인 코드를 봇 토큰으로 바꾼다(`oauth.v2.access`) — 설치 줄이 아직 없는 호출."""
    return slots.api.resolve().oauth_access(code, redirect_uri)


class SlackClient:
    def __init__(self, installation: SlackInstallation) -> None:
        self.installation = installation

    def post_message(self, channel: str, text: str, blocks: Blocks = ()) -> PostedMessage:
        return slots.api.resolve().post_message(self.installation.secret, channel, text, blocks)

    def update_message(self, channel: str, ts: str, text: str, blocks: Blocks = ()) -> None:
        slots.api.resolve().update_message(self.installation.secret, channel, ts, text, blocks)

    def post_ephemeral(self, channel: str, user: str, text: str) -> None:
        slots.api.resolve().post_ephemeral(self.installation.secret, channel, user, text)

    def users_info(self, user: str) -> SlackUser:
        return slots.api.resolve().users_info(self.installation.secret, user)

    def bot_channels(self) -> Sequence[SlackChannel]:
        return slots.api.resolve().bot_channels(self.installation.secret)
