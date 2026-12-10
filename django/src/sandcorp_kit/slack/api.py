"""Slot `slack.api` 의 인터페이스(spec/modules/slack.md 「어댑터」) — Slack Web API 한 계정.

어댑터는 `SlackClient`(`client.py`) 만 부른다. 토큰은 호출마다 인자로 받는다(어댑터는 설치 줄을
모른다). `ok:false` 는 갈래 오류로 올린다 — 인증 무효는 `NotPermitted(code="slack_auth_invalid")`,
`channel_not_found`·`not_in_channel`·`is_archived` 는 `Rejected(code="slack_channel")`,
`ratelimited`·5xx·시간 초과는 `Transient`, 그 밖은 `Rejected(code="slack_error")`.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Protocol

Blocks = Sequence[Mapping[str, object]]


@dataclass(frozen=True, slots=True)
class PostedMessage:
    channel: str
    ts: str


@dataclass(frozen=True, slots=True)
class SlackUser:
    """`users.info` 에서 판단에 쓰는 칸만. `email` 은 메일을 비공개로 둔 사용자면 None."""

    id: str
    team_id: str
    deleted: bool
    is_bot: bool
    is_restricted: bool
    is_ultra_restricted: bool
    email: str | None


@dataclass(frozen=True, slots=True)
class SlackChannel:
    """`users.conversations` 한 줄 — 봇이 들어 있는 공개 채널. 카드를 올릴 곳을 고르는 데 쓴다."""

    id: str
    name: str


@dataclass(frozen=True, slots=True)
class OAuthGrant:
    """`oauth.v2.access` 의 답에서 쓰는 칸. `bot_token` 은 비밀 — 로그·오류에 쓰지 않는다."""

    team_id: str
    bot_token: str = field(repr=False)
    bot_user_id: str
    # 설치를 승인한 Slack 사용자 id(이메일이 아니다).
    installed_by: str
    # 워크스페이스 이름(`team.name`) — 없으면 빈 글. 설정 화면이 team id 대신 보인다.
    team_name: str = ""


class SlackApi(Protocol):
    def authorize_url(self, state: str, redirect_uri: str, scopes: Sequence[str]) -> str: ...

    def oauth_access(self, code: str, redirect_uri: str) -> OAuthGrant: ...

    def post_message(
        self, token: str, channel: str, text: str, blocks: Blocks
    ) -> PostedMessage: ...

    def update_message(
        self, token: str, channel: str, ts: str, text: str, blocks: Blocks
    ) -> None: ...

    def post_ephemeral(self, token: str, channel: str, user: str, text: str) -> None:
        """`chat.postEphemeral` — `user` 에게만 보이는 글 하나(채널에 남지 않는다)."""
        ...

    def users_info(self, token: str, user: str) -> SlackUser: ...

    def auth_revoke(self, token: str) -> None:
        """`auth.revoke` — 이 봇 토큰을 Slack 쪽에서 폐기한다(끊기가 토큰을 지우기 전에 부른다)."""
        ...

    def respond(self, url: str, text: str) -> None:
        """`response_url` 로 눌린 사람에게만 보이는(ephemeral) 글 하나 — 토큰이 없어도 된다.

        주소는 Slack 의 `hooks.slack.com` 만(`response_url.problem`) — 아니면 `Rejected`."""
        ...

    def bot_channels(self, token: str) -> Sequence[SlackChannel]:
        """`users.conversations`(공개 채널, 봇이 든 곳) — 다음 쪽 표지가 없을 때까지 읽는다."""
        ...
