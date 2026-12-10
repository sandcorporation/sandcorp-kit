"""`SlackClient` — Slack API 를 부르는 **한 곳**(spec/modules/slack.md 「토큰 무효·앱 제거」).

설치 줄 하나의 봇 토큰으로 `slack.api` 어댑터를 부른다. 토큰은 인자로만 어댑터에 넘기고 어디에도
남기지 않는다. 어댑터가 인증 무효(`NotPermitted`, `code=slack_auth_invalid`)를 올리면 **오류를
올리기 전에** 설치 줄을 `mark_invalid` 하고(한 번만 이기는 조건부 전이) 그 오류를 그대로 올린다 —
이후 보내기는 `require_connected` 가 막는다. 그 밖의 오류는 그대로 올린다.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence

from sandcorp_kit.core.errors import NotPermitted
from sandcorp_kit.slack import service, slots
from sandcorp_kit.slack.api import (
    Blocks,
    OAuthGrant,
    PostedMessage,
    SlackApi,
    SlackChannel,
    SlackUser,
)
from sandcorp_kit.slack.models import SlackInstallation


def authorize_url(state: str, redirect_uri: str, scopes: Sequence[str]) -> str:
    """사용자를 보낼 Slack 승인 주소 — 설치 줄이 아직 없는 호출이라 클래스 밖 함수다."""
    return slots.api.resolve().authorize_url(state, redirect_uri, scopes)


def oauth_access(code: str, redirect_uri: str) -> OAuthGrant:
    """승인 코드를 봇 토큰으로 바꾼다(`oauth.v2.access`) — 설치 줄이 아직 없는 호출."""
    return slots.api.resolve().oauth_access(code, redirect_uri)


def respond(url: str, text: str) -> None:
    """`response_url`(Slack 의 `hooks.slack.com` 만)로 누른 사람에게만 보이는 글 하나 — 토큰 없는
    호출이라(끊긴 설치의 단추에도 쓴다) 설치 줄 밖 함수다."""
    slots.api.resolve().respond(url, text)


AUTH_INVALID_CODE = "slack_auth_invalid"


class SlackClient:
    def __init__(self, installation: SlackInstallation) -> None:
        self.installation = installation

    def _call[T](self, call: Callable[[SlackApi, str], T], *, mark: bool = True) -> T:
        """어댑터를 부르되 인증 무효면 먼저 표시한다 — 모든 메서드가 이 길 하나로 나간다.
        `mark=False` 는 토큰 폐기(`auth_revoke`) 하나 — 끊는 중이라 무효 표시를 남기지 않는다."""
        try:
            return call(slots.api.resolve(), self.installation.secret)
        except NotPermitted as error:
            if mark and error.code == AUTH_INVALID_CODE:
                service.mark_invalid(self.installation, service.REASON_INVALID_AUTH)
            raise

    def post_message(self, channel: str, text: str, blocks: Blocks = ()) -> PostedMessage:
        return self._call(lambda api, token: api.post_message(token, channel, text, blocks))

    def update_message(self, channel: str, ts: str, text: str, blocks: Blocks = ()) -> None:
        self._call(lambda api, token: api.update_message(token, channel, ts, text, blocks))

    def post_ephemeral(self, channel: str, user: str, text: str) -> None:
        self._call(lambda api, token: api.post_ephemeral(token, channel, user, text))

    def auth_revoke(self) -> None:
        """Slack 쪽에서 이 봇 토큰을 폐기한다(`auth.revoke`) — 끊기가 토큰을 지우기 전에 부른다."""
        self._call(lambda api, token: api.auth_revoke(token), mark=False)

    def users_info(self, user: str) -> SlackUser:
        return self._call(lambda api, token: api.users_info(token, user))

    def bot_channels(self) -> Sequence[SlackChannel]:
        return self._call(lambda api, token: api.bot_channels(token))
