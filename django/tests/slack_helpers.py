"""Slack 시험 도우미 — 서명한 `block_actions` 요청·연결된 설치 줄·기록하는 카드 종류.

비밀은 Slack 공식 문서의 예시 값만 쓴다(서명 키). 봇 토큰은 fake 작업 공간을 여는 이름표일 뿐이다.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

from django.contrib.auth.models import User
from django.test import Client

from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Membership, Tenant
from sandcorp_kit.perm.models import Role
from sandcorp_kit.slack import fake, service, signing
from sandcorp_kit.slack.cards import CardAction, CardKind, CardView
from sandcorp_kit.slack.client import SlackClient
from sandcorp_kit.slack.models import SlackCard, SlackInstallation

SECRET = "8f742231b10e8888abcd99yyyzzz85a5"  # Slack 공식 문서 예시 서명 키
TOKEN = "xoxb-fake-token-1"  # fake 작업 공간 이름표
PATH = "/kit/slack/interactivity/"
EVENTS = "/kit/slack/events/"
NOW = datetime(2026, 3, 10, 12, 0, tzinfo=UTC)
TS = str(int(NOW.timestamp()))
TEAM = "T0001"
CHANNEL = "C0001"
EMAIL = "teacher@school.test"
# Slack 문서 예시 모양의 `response_url`(가짜 값)
RESPONSE_URL = "https://hooks.slack.com/actions/T0001/1234567890/abcdefghijklmnop"


def form_body(payload: dict[str, object]) -> bytes:
    return urlencode({"payload": json.dumps(payload)}).encode()


def block_actions(
    *,
    team: str = TEAM,
    user: str = "U0001",
    user_team: str | None = None,
    channel: str = CHANNEL,
    ts: str = "1700000000.000001",
    action_id: str = "demo:approve",
    trigger: str = "trigger-1",
    response_url: str | None = None,
) -> dict[str, object]:
    """Slack 이 보내는 `block_actions` 의 우리가 읽는 칸(나머지 칸은 모양만 맞춘다)."""
    found: dict[str, object] = {
        "type": "block_actions",
        "team": {"id": team, "domain": "school"},
        "user": {"id": user, "team_id": user_team or team, "username": "teacher"},
        "api_app_id": "A0APP",
        "container": {"type": "message", "message_ts": ts, "channel_id": channel},
        "trigger_id": trigger,
        "channel": {"id": channel, "name": "general"},
        "message": {"type": "message", "ts": ts},
        "actions": [
            {
                "action_id": action_id,
                "block_id": "b1",
                "type": "button",
                "value": "ignored",
                "action_ts": "1700000001.000100",
            }
        ],
    }
    if response_url is not None:
        found["response_url"] = response_url
    return found


def signed(
    body: bytes, *, secret: str = SECRET, ts: str = TS, signature: str | None = None
) -> dict[str, str]:
    return {
        signing.TIMESTAMP_HEADER: ts,
        signing.SIGNATURE_HEADER: signature or signing.sign(secret, ts, body),
    }


def post(
    body: bytes, headers: dict[str, str], *, client: Client | None = None, **extra: str
) -> Any:  # Any: 시험 클라이언트 응답(`json()` 을 쓴다)
    return (client or Client()).post(
        PATH,
        data=body,
        content_type="application/x-www-form-urlencoded",
        headers={**headers, **extra},
    )


@dataclass(slots=True)
class Recorder:
    """카드 종류 `demo` — 처리기가 받은 눌림을 쌓고, 그릴 때마다 글을 센다."""

    actions: list[CardAction] = field(default_factory=list)
    drawn: int = 0
    # 대상 id → 지금 상태(없으면 `approved`). 시험이 바꾸면 다음 그리기에 반영된다.
    states: dict[str, str] = field(default_factory=dict)

    def handle(self, ctx: CardAction) -> str:
        self.actions.append(ctx)
        return "approved"

    def render(self, tenant: Tenant, target_id: str) -> CardView:
        self.drawn += 1
        state = self.states.get(target_id, "approved")
        return CardView(state, f"주문 {target_id}: {'승인됨' if state == 'approved' else state}")

    def kind(self) -> CardKind:
        return CardKind("demo", "demo", self.handle, self.render)


@dataclass(slots=True)
class Workspace:
    tenant: Tenant
    installation: SlackInstallation
    fake: fake.Workspace
    card: SlackCard


def connect(tenant: Tenant, *, team: str = TEAM, token: str = TOKEN) -> Workspace:
    """테넌트에 설치 줄·fake 작업 공간(`U0001` 은 `EMAIL`)·게시된 카드 하나를 둔다."""
    space = fake.workspace(token, team, channels=(CHANNEL,))
    fake.add_user(space, "U0001", email=EMAIL)
    with with_tenant(tenant):
        installation = service.store_installation(
            tenant, team_id=team, bot_token=token, bot_user_id="U0BOT"
        )
        posted = SlackClient(installation).post_message(CHANNEL, "주문")
        card = SlackCard.objects.create(
            tenant=tenant,
            installation=installation,
            target_kind="demo",
            target_id="order-1",
            channel=CHANNEL,
            ts=posted.ts,
            posted_at=NOW,
            last_state="pending",
        )
    return Workspace(tenant, installation, space, card)


def teacher(tenant: Tenant, email: str = EMAIL) -> Membership:
    user = User.objects.create(username=f"{email.split('@')[0]}-{tenant.slug}", email=email)
    return Membership.objects.create(tenant=tenant, user=user, status="active")


CALLBACK = "/kit/slack/oauth/callback/"
INSTALL = "/kit/slack/install/"
DISCONNECT = "/kit/slack/disconnect/"
RETURN = "/settings/slack"


def manager(tenant: Tenant, name: str = "park", *scopes: str) -> Client:
    """`slack.manage`(또는 준 스코프)만 가진 그 테넌트 멤버의 세션."""
    from tests.people import login, member

    key = f"slack_{name}_{tenant.slug}"
    Role.objects.create(
        tenant=tenant, key=key, name=key, scopes=sorted(scopes or ("slack.manage",))
    )
    return login(member(tenant, f"{name}_{tenant.slug}", key))


def tenant_header(tenant: Tenant) -> dict[str, str]:
    return {"X-Tenant": tenant.slug}


def start_install(client: Client, tenant: Tenant) -> str:
    """`POST install/` 로 받은 승인 주소에서 state 를 꺼낸다."""
    reply = client.post(INSTALL, headers=tenant_header(tenant))
    assert reply.status_code == 200, reply.content
    return str(parse_qs(urlsplit(reply.json()["authorize_url"]).query)["state"][0])


def callback(
    client: Client, *, headers: dict[str, str] | None = None, **query: str
) -> tuple[int, dict[str, str]]:
    """콜백을 부르고 (상태 코드, 돌려보낸 주소의 쿼리)를 준다."""
    reply = client.get(CALLBACK, query, headers=headers or {})
    location = reply["Location"] if reply.status_code == 302 else ""
    return reply.status_code, {k: v[0] for k, v in parse_qs(urlsplit(location).query).items()}


def event_body(
    event: dict[str, object] | None = None,
    *,
    team: str = TEAM,
    event_time: int | None = None,
    kind: str = "event_callback",
) -> bytes:
    """Events API 봉투(JSON). 기본 사건은 `app_uninstalled`."""
    envelope: dict[str, object] = {
        "token": "ignored",
        "team_id": team,
        "api_app_id": "A0APP",
        "event": event or {"type": "app_uninstalled"},
        "type": kind,
        "event_id": "Ev0001",
        "event_time": int(NOW.timestamp()) if event_time is None else event_time,
    }
    return json.dumps(envelope).encode()


def post_events(
    body: bytes, headers: dict[str, str], *, client: Client | None = None, **extra: str
) -> Any:
    return (client or Client()).post(
        EVENTS, data=body, content_type="application/json", headers={**headers, **extra}
    )
