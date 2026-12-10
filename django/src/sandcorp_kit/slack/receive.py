"""interactivity 받기(spec/modules/slack.md 「받기」) — 서명 → 테넌트 결정 → Outbox → 빈 200.

테넌트는 **서명된 본문의 `team.id` 가 가리키는 연결된 설치 줄**로만 정한다(호스트·쿼리·`X-Tenant`
는 보지 않는다). 호출 없이 3초 안에 답하려고 일은 Outbox 로 넘긴다. 같은 요청의 재전송은
`slack:<team_id>:<trigger_id>` 키라 행이 하나다. 비밀(`token`·`response_url`)은 옮기지 않는다.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any
from urllib.parse import parse_qs

from sandcorp_kit.audit.security import record_security
from sandcorp_kit.core import outbox
from sandcorp_kit.core.errors import InvalidArgs
from sandcorp_kit.slack import service, signing
from sandcorp_kit.slack.payload import field

TOPIC_INTERACTION = "slack.interaction"
ACTION_UNKNOWN_TEAM = "slack.unknown_team"
MAX_BODY = 1024 * 1024


def _payload(body: bytes) -> dict[str, Any]:
    forms = parse_qs(body.decode("utf-8", errors="replace"), keep_blank_values=True)
    raw = forms.get("payload", [""])[0]
    try:
        found = json.loads(raw)
    except ValueError as error:
        raise InvalidArgs("payload 가 JSON 이 아니다") from error
    if not isinstance(found, dict):
        raise InvalidArgs("payload 가 객체가 아니다")
    return found


def interactivity(headers: Mapping[str, str], body: bytes) -> None:
    """받은 한 건을 처리한다. 돌아오면 200 빈 본문이다. 오류는 갈래로 올린다."""
    if len(body) > MAX_BODY:
        raise InvalidArgs("본문이 너무 크다")
    signing.verify(headers, body)
    payload = _payload(body)
    if payload.get("type") != "block_actions":
        return
    team_id = field(payload, "team", "id")
    trigger_id = field(payload, "trigger_id")
    actions = payload.get("actions")
    first = actions[0] if isinstance(actions, list) and actions else None
    action_id = field(first, "action_id")
    user_id = field(payload, "user", "id")
    if not (team_id and trigger_id and action_id and user_id):
        raise InvalidArgs("block_actions 칸이 모자라다")
    channel_id = field(payload, "channel", "id")
    message_ts = field(payload, "message", "ts")
    if not (channel_id and message_ts):  # 모달 등 — 카드가 아니다
        return
    installation = service.find_connected(team_id)
    if installation is None:
        record_security(ACTION_UNKNOWN_TEAM, "no_installation")
        return
    outbox.enqueue(
        TOPIC_INTERACTION,
        {
            "team_id": team_id,
            "user": {"id": user_id, "team_id": field(payload, "user", "team_id")},
            "channel": {"id": channel_id},
            "message": {"ts": message_ts},
            "action_id": action_id,
            "trigger_id": trigger_id,
        },
        idempotency_key=f"slack:{team_id}:{trigger_id}",
        tenant=installation.tenant,
    )
