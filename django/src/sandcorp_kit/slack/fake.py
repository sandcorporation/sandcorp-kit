"""fake Slack 어댑터 — 시험·데모용. 실제 Slack 처럼 조건부로 답한다.

작업 공간(`workspace`)을 봇 토큰으로 열어 두면 그 토큰만 통한다: 모르는 토큰은 `invalid_auth`,
없는 채널은 `channel_not_found`, 봇이 들지 않은 채널은 `not_in_channel`. 상태는 프로세스
메모리(`WORKSPACES`·`CALLS`)에 있고 시험·데모 픽스처가 `reset()` 으로 비운다.
`Workspace.fail` 에 넣은 오류는 다음 호출이 차례로 던진다(`ratelimited` 같은 일시 오류 주입).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import ClassVar
from urllib.parse import urlencode

from sandcorp_kit.core.errors import NotPermitted, Rejected
from sandcorp_kit.core.ext.adapter import Adapter
from sandcorp_kit.slack import response_url
from sandcorp_kit.slack.api import Blocks, OAuthGrant, PostedMessage, SlackChannel, SlackUser


@dataclass(slots=True)
class FakeMessage:
    text: str
    blocks: list[Mapping[str, object]]
    updates: int = 0


@dataclass(frozen=True, slots=True)
class Ephemeral:
    """`chat.postEphemeral` 로 받은 글 하나 — `user` 에게만 보인다."""

    channel: str
    user: str
    text: str


@dataclass(frozen=True, slots=True)
class Response:
    """`response_url` 로 보낸 글 하나 — 눌린 사람에게만 보인다(주소는 Slack 것이어야 받는다)."""

    url: str
    text: str


@dataclass(slots=True)
class Workspace:
    team_id: str
    bot_user_id: str
    # 채널 id → 봇이 들어 있나.
    channels: dict[str, bool] = field(default_factory=dict)
    # 채널 id → 이름(없으면 id 소문자).
    names: dict[str, str] = field(default_factory=dict)
    users: dict[str, SlackUser] = field(default_factory=dict)
    messages: dict[tuple[str, str], FakeMessage] = field(default_factory=dict)
    ephemerals: list[Ephemeral] = field(default_factory=list)
    fail: list[Exception] = field(default_factory=list)
    seq: int = 0


@dataclass(slots=True)
class Grant:
    """`oauth.v2.access` 로 바꿔 줄 승인 코드 하나 — 코드는 한 번만 통한다(Slack 처럼)."""

    team_id: str
    bot_token: str
    bot_user_id: str
    installed_by: str
    redirect_uri: str | None
    team_name: str = ""


# 승인 코드 → 승인. `grant` 가 열고 `oauth_access` 가 한 번 쓴다.
GRANTS: dict[str, Grant] = {}
# 봇 토큰 → 작업 공간. 호출 기록은 토큰 없이 (메서드, 채널, ts) 만.
WORKSPACES: dict[str, Workspace] = {}
CALLS: list[tuple[str, str, str]] = []
# `response_url` 로 간 글. `RESPOND_FAIL` 에 넣은 오류는 다음 `respond` 가 차례로 던진다.
RESPONSES: list[Response] = []
RESPOND_FAIL: list[Exception] = []


def reset() -> None:
    WORKSPACES.clear()
    GRANTS.clear()
    CALLS.clear()
    RESPONSES.clear()
    RESPOND_FAIL.clear()


def workspace(
    token: str,
    team_id: str,
    *,
    bot_user_id: str = "U0BOT",
    channels: Sequence[str] = ("C0001",),
) -> Workspace:
    """봇 토큰 하나를 연다 — `channels` 는 봇이 든 채널."""
    found = Workspace(team_id, bot_user_id, channels=dict.fromkeys(channels, True))
    WORKSPACES[token] = found
    return found


def revoke(token: str) -> None:
    """봇 토큰을 무효로 만든다 — 이후 그 토큰의 호출은 Slack 처럼 `invalid_auth` 다."""
    WORKSPACES.pop(token, None)


def grant(
    code: str,
    team_id: str,
    *,
    bot_token: str = "xoxb-fake-granted",
    bot_user_id: str = "U0BOT",
    installed_by: str = "U0001",
    redirect_uri: str | None = None,
    channels: Sequence[str] = ("C0001",),
    team_name: str = "",
) -> Workspace:
    """승인 코드 `code` 하나를 연다 — 교환하면 그 team 의 작업 공간이 열려 있다.

    `redirect_uri` 를 주면 교환 때 같은 값이어야 한다(Slack 은 `bad_redirect_uri`).
    """
    GRANTS[code] = Grant(team_id, bot_token, bot_user_id, installed_by, redirect_uri, team_name)
    return workspace(bot_token, team_id, bot_user_id=bot_user_id, channels=channels)


def add_user(
    found: Workspace,
    user_id: str,
    *,
    email: str | None = None,
    restricted: bool = False,
    ultra_restricted: bool = False,
    deleted: bool = False,
    bot: bool = False,
) -> SlackUser:
    user = SlackUser(user_id, found.team_id, deleted, bot, restricted, ultra_restricted, email)
    found.users[user_id] = user
    return user


class FakeSlackApi(Adapter):
    name: ClassVar[str] = "fake"
    fake: ClassVar[bool] = True

    def _open(self, token: str) -> Workspace:
        found = WORKSPACES.get(token)
        if found is None:
            raise NotPermitted("invalid_auth", code="slack_auth_invalid")
        if found.fail:
            raise found.fail.pop(0)
        return found

    def _channel(self, found: Workspace, channel: str) -> None:
        member = found.channels.get(channel)
        if member is None:
            raise Rejected("channel_not_found", code="slack_channel")
        if not member:
            raise Rejected("not_in_channel", code="slack_channel")

    def authorize_url(self, state: str, redirect_uri: str, scopes: Sequence[str]) -> str:
        query = urlencode(
            {
                "client_id": "fake-client",
                "scope": ",".join(scopes),
                "state": state,
                "redirect_uri": redirect_uri,
            }
        )
        return f"https://slack.com/oauth/v2/authorize?{query}"

    def oauth_access(self, code: str, redirect_uri: str) -> OAuthGrant:
        found = GRANTS.pop(code, None)  # 코드는 한 번만 — 다시 쓰면 Slack 처럼 invalid_code
        if found is None:
            raise Rejected("invalid_code", code="slack_error")
        if found.redirect_uri is not None and found.redirect_uri != redirect_uri:
            raise Rejected("bad_redirect_uri", code="slack_error")
        if found.bot_token not in WORKSPACES:  # 열어 둔 작업 공간이 지워졌다
            raise Rejected("invalid_code", code="slack_error")
        workspace_ = WORKSPACES[found.bot_token]
        if workspace_.fail:
            raise workspace_.fail.pop(0)
        return OAuthGrant(
            found.team_id,
            found.bot_token,
            found.bot_user_id,
            found.installed_by,
            found.team_name,
        )

    def post_message(self, token: str, channel: str, text: str, blocks: Blocks) -> PostedMessage:
        found = self._open(token)
        self._channel(found, channel)
        found.seq += 1
        ts = f"1700000000.{found.seq:06d}"
        found.messages[(channel, ts)] = FakeMessage(text, list(blocks))
        CALLS.append(("chat.postMessage", channel, ts))
        return PostedMessage(channel, ts)

    def update_message(self, token: str, channel: str, ts: str, text: str, blocks: Blocks) -> None:
        found = self._open(token)
        self._channel(found, channel)
        message = found.messages.get((channel, ts))
        if message is None:
            raise Rejected("message_not_found", code="slack_error")
        message.text, message.blocks = text, list(blocks)
        message.updates += 1
        CALLS.append(("chat.update", channel, ts))

    def post_ephemeral(self, token: str, channel: str, user: str, text: str) -> None:
        found = self._open(token)
        self._channel(found, channel)
        if user not in found.users:  # Slack: 이 작업 공간 사용자가 아니면 user_not_in_channel
            raise Rejected("user_not_in_channel", code="slack_error")
        found.ephemerals.append(Ephemeral(channel, user, text))
        CALLS.append(("chat.postEphemeral", channel, user))

    def auth_revoke(self, token: str) -> None:
        self._open(token)  # 모르는 토큰은 Slack 처럼 invalid_auth
        del WORKSPACES[token]  # 폐기한 토큰은 그다음부터 통하지 않는다
        CALLS.append(("auth.revoke", "", ""))

    def respond(self, url: str, text: str) -> None:
        found = response_url.problem(url)
        if found:
            raise Rejected(f"response_url 이 틀렸다: {found}", code="slack_error")
        if RESPOND_FAIL:
            raise RESPOND_FAIL.pop(0)
        RESPONSES.append(Response(url, text))

    def users_info(self, token: str, user: str) -> SlackUser:
        found = self._open(token)
        known = found.users.get(user)
        if known is None:
            raise Rejected("user_not_found", code="slack_error")
        return known

    def bot_channels(self, token: str) -> Sequence[SlackChannel]:
        found = self._open(token)
        CALLS.append(("users.conversations", "", ""))
        return [
            SlackChannel(channel, found.names.get(channel, channel.lower()))
            for channel, member in found.channels.items()
            if member
        ]
