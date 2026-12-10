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

from sandcorp_kit.core.errors import NotPermitted, Rejected
from sandcorp_kit.core.ext.adapter import Adapter
from sandcorp_kit.slack.api import Blocks, PostedMessage, SlackUser


@dataclass(slots=True)
class FakeMessage:
    text: str
    blocks: list[Mapping[str, object]]
    updates: int = 0


@dataclass(slots=True)
class Workspace:
    team_id: str
    bot_user_id: str
    # 채널 id → 봇이 들어 있나.
    channels: dict[str, bool] = field(default_factory=dict)
    users: dict[str, SlackUser] = field(default_factory=dict)
    messages: dict[tuple[str, str], FakeMessage] = field(default_factory=dict)
    fail: list[Exception] = field(default_factory=list)
    seq: int = 0


# 봇 토큰 → 작업 공간. 호출 기록은 토큰 없이 (메서드, 채널, ts) 만.
WORKSPACES: dict[str, Workspace] = {}
CALLS: list[tuple[str, str, str]] = []


def reset() -> None:
    WORKSPACES.clear()
    CALLS.clear()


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

    def users_info(self, token: str, user: str) -> SlackUser:
        found = self._open(token)
        known = found.users.get(user)
        if known is None:
            raise Rejected("user_not_found", code="slack_error")
        return known
