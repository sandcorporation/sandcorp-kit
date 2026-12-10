"""Slack 이 보내는 두 입구(spec/modules/slack.md 「받기」·「토큰 무효·앱 제거」).

`interactivity` — 서명 → 테넌트 결정 → Outbox → 빈 200. `events` — 같은 서명 → `team_id` 로 설치 줄
→ 조건부 전이(`mark_invalid`) → 200. 둘 다 아래 규칙을 따른다.

테넌트는 **서명된 본문의 `team.id` 가 가리키는 연결된 설치 줄**로만 정한다(호스트·쿼리·`X-Tenant`
는 보지 않는다). 호출 없이 3초 안에 답하려고 일은 Outbox 로 넘긴다. 같은 요청의 재전송은
`slack:<team_id>:<trigger_id>` 키라 행이 하나다. `token` 은 옮기지 않는다. `response_url` 은
Slack 주소일 때만 옮긴다(본인 답에 쓴다).
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any
from urllib.parse import parse_qs

from sandcorp_kit.audit.security import record_security
from sandcorp_kit.core import outbox
from sandcorp_kit.core.errors import InvalidArgs
from sandcorp_kit.slack import replies, response_url, service, signing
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
    reply_to = field(payload, "response_url")
    if response_url.problem(reply_to):  # Slack 주소가 아니면 버린다(열린 요청 막기)
        reply_to = ""
    row: dict[str, object] = {
        "team_id": team_id,
        "user": {"id": user_id, "team_id": field(payload, "user", "team_id")},
        "channel": {"id": channel_id},
        "message": {"ts": message_ts},
        "action_id": action_id,
        "trigger_id": trigger_id,
    }
    if reply_to:
        row["response_url"] = reply_to
    installation = service.find_connected(team_id)
    if installation is None:
        gone = service.find_disconnected(team_id)
        record_security(
            ACTION_UNKNOWN_TEAM, "disconnected" if gone else "no_installation", global_row=True
        )
        if gone is not None and reply_to:
            # 해제한 team 의 단추 — 토큰이 없으니 `response_url` 로 본인에게만 알린다(Outbox).
            replies.queue(gone, row, replies.text("DISCONNECTED"), trigger=trigger_id)
        return
    outbox.enqueue(
        TOPIC_INTERACTION,
        row,
        idempotency_key=f"slack:{team_id}:{trigger_id}",
        tenant=installation.tenant,
    )


ACTION_STALE_EVENT = "slack.stale_event"


def _json(body: bytes) -> dict[str, Any]:
    try:
        found = json.loads(body)
    except ValueError as error:
        raise InvalidArgs("본문이 JSON 이 아니다") from error
    if not isinstance(found, dict):
        raise InvalidArgs("본문이 객체가 아니다")
    return found


def _invalidation(event: Any) -> str:
    """이 사건이 설치를 무효로 만드나 — 까닭을 주고, 아니면 빈 글.

    `app_uninstalled` 는 늘, `tokens_revoked` 는 **봇** 토큰(`tokens.bot`)이 비지 않을 때만(사용자
    토큰 폐기는 이 모듈이 쓰지 않는다)."""
    kind = field(event, "type")
    if kind == "app_uninstalled":
        return service.REASON_APP_UNINSTALLED
    if kind == "tokens_revoked":
        tokens = event.get("tokens") if isinstance(event, dict) else None
        bots = tokens.get("bot") if isinstance(tokens, dict) else None
        if isinstance(bots, list) and bots:
            return service.REASON_TOKENS_REVOKED
    return ""


def events(headers: Mapping[str, str], body: bytes) -> str | None:
    """Events API 한 건. `url_verification` 이면 `challenge` 를 주고, 아니면 None(= 빈 200).

    서명은 interactivity 와 같다. 테넌트는 서명된 본문의 `team_id` 가 가리키는 해제 전 설치 줄로만
    정한다(그런 줄이 없으면 200 + 보안 기록 `slack.unknown_team`). 재전송·이미 무효인 줄은
    `mark_invalid` 가 조건부 전이라 0행이고, **설치 시각보다 앞선 사건**(`event_time`)은 재설치 뒤에
    늦게 온 옛 사건이라 무시한다(보안 기록 `slack.stale_event`) — 새 연결을 무효로 만들지 않는다.
    """
    if len(body) > MAX_BODY:
        raise InvalidArgs("본문이 너무 크다")
    signing.verify(headers, body)
    envelope = _json(body)
    kind = envelope.get("type")
    if kind == "url_verification":
        challenge = field(envelope, "challenge")
        if not challenge:
            raise InvalidArgs("challenge 가 없다")
        return challenge
    if kind != "event_callback":
        return None
    reason = _invalidation(envelope.get("event"))
    if not reason:
        return None
    team_id = field(envelope, "team_id")
    if not team_id:
        raise InvalidArgs("team_id 가 없다")
    installation = service.find_live(team_id)
    if installation is None:
        record_security(ACTION_UNKNOWN_TEAM, "no_installation", global_row=True)
        return None
    when = envelope.get("event_time")
    # `event_time` 은 정수 초라 설치 시각도 초로 내려 비교한다 — 같은 초의 사건은 새 것이다.
    if isinstance(when, int) and when < int(installation.installed_at.timestamp()):
        record_security(ACTION_STALE_EVENT, "before_install", tenant_id=installation.tenant_id)
        return None
    service.mark_invalid(installation, reason)
    return None
