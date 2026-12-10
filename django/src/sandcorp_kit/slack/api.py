"""Slot `slack.api` 의 인터페이스(spec/modules/slack.md 「어댑터」) — Slack Web API 한 계정.

어댑터는 `SlackClient`(`client.py`) 만 부른다. 토큰은 호출마다 인자로 받는다(어댑터는 설치 줄을
모른다). `ok:false` 는 갈래 오류로 올린다 — 인증 무효는 `NotPermitted(code="slack_auth_invalid")`,
`channel_not_found`·`not_in_channel`·`is_archived` 는 `Rejected(code="slack_channel")`,
`ratelimited`·5xx·시간 초과는 `Transient`, 그 밖은 `Rejected(code="slack_error")`.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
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


class SlackApi(Protocol):
    def post_message(
        self, token: str, channel: str, text: str, blocks: Blocks
    ) -> PostedMessage: ...

    def update_message(
        self, token: str, channel: str, ts: str, text: str, blocks: Blocks
    ) -> None: ...

    def users_info(self, token: str, user: str) -> SlackUser: ...
