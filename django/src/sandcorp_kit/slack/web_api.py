"""Slack Web API `http` 어댑터(spec/modules/slack.md 「어댑터」).

계정 옵션은 `SANDCORP_KIT["ADAPTERS"]["slack.api"]["http"][<계정>]["OPTIONS"]` =
`{"CLIENT_ID", "CLIENT_SECRET", "API_BASE"}`. `API_BASE`(기본 `https://slack.com`)는 Web API 호출
(`/api/…`)과 승인 화면(`/oauth/v2/authorize`)의 뿌리 하나다. 호출은 관문(`core.outbound`)
`configured` 전송기로만 하고 출처는 그 뿌리 하나 — 봇 토큰(`Authorization: Bearer`)은 이 뿌리의
정해진 요청에만 실리고 리다이렉트는 따라가지 않는다. 시험은 `transport=` 에 `FakeNetwork` 위
전송기를 건다. 인스턴스는 Slot `slack.api` 경계만 만든다.
"""

from __future__ import annotations

import base64
from collections.abc import Mapping, Sequence
from typing import ClassVar, cast
from urllib.parse import urlencode

from sandcorp_kit.core.errors import KitConfigError, NotPermitted, Rejected, Transient
from sandcorp_kit.core.ext import AccountRef, Adapter
from sandcorp_kit.core.outbound import (
    Header,
    Limits,
    Network,
    OutboundFailed,
    OutboundRefused,
    Reply,
    Target,
    Transmitter,
    configured,
    parse,
)
from sandcorp_kit.slack import conf, response_url
from sandcorp_kit.slack.api import Blocks, OAuthGrant, PostedMessage, SlackChannel, SlackUser

JSONObject = dict[str, object]

AUTHORIZE_PATH = "/oauth/v2/authorize"
OAUTH_PATH = "/api/oauth.v2.access"
POST_PATH = "/api/chat.postMessage"
UPDATE_PATH = "/api/chat.update"
EPHEMERAL_PATH = "/api/chat.postEphemeral"
REVOKE_PATH = "/api/auth.revoke"
USERS_PATH = "/api/users.info"
CONVERSATIONS_PATH = "/api/users.conversations"
# 쪽 수 상한 — 다음 쪽 표지가 끝없이 돌아도 멈춘다(쪽당 200개, 곧 1만 채널).
MAX_PAGES = 50
PAGE_SIZE = 200

AUTH_INVALID = frozenset({"invalid_auth", "token_revoked", "account_inactive", "not_authed"})
CHANNEL_ERRORS = frozenset({"channel_not_found", "not_in_channel", "is_archived"})


class SlackHttpApi(Adapter):
    name: ClassVar[str] = "http"
    fake: ClassVar[bool] = False
    required_options: ClassVar[frozenset[str]] = frozenset({"CLIENT_ID", "CLIENT_SECRET"})

    def __init__(
        self,
        options: Mapping[str, object],
        *,
        account: AccountRef,
        transport: Transmitter | None = None,
    ) -> None:
        super().__init__(options, account=account)
        self.base = conf.api_base(options)  # 틀린 값은 여기서 설정 오류
        self.transport = transport

    @staticmethod
    def transmitter(
        options: Mapping[str, object], *, network: Network | None = None
    ) -> Transmitter:
        """계정 옵션으로 만든 전송기 — 출처는 `API_BASE` 하나, `API` 한도.

        client 비밀은 토큰 교환 요청에만, 봇 토큰은 메시지·사용자 조회 요청에만 실린다."""
        base = conf.api_base(options)
        key, secret = str(options.get("CLIENT_ID", "")), str(options.get("CLIENT_SECRET", ""))
        basic = base64.b64encode(f"{key}:{secret}".encode()).decode()
        oauth = Target(parse(base + OAUTH_PATH).origin, "POST", OAUTH_PATH)
        origin = oauth.origin
        return configured(
            "slack.http",
            # `response_url` 답은 Slack 의 hooks 출처로만(비밀 없음 — 토큰은 이 출처에 안 간다)
            origins=[origin, response_url.ORIGIN],
            limits=Limits.API,
            credentials=[Header("Authorization", f"Basic {basic}", to=oauth)],
            bearer_to=[
                Target(origin, "POST", POST_PATH),
                Target(origin, "POST", UPDATE_PATH),
                Target(origin, "POST", EPHEMERAL_PATH),
                Target(origin, "POST", REVOKE_PATH),
                Target(origin, "GET", USERS_PATH),
                Target(origin, "GET", CONVERSATIONS_PATH),
            ],
            network=network,
        )

    # --- 호출 ---

    def _fetch(
        self,
        method: str,
        url: str,
        *,
        token: str | None = None,
        json: JSONObject | None = None,
        form: Mapping[str, str] | None = None,
    ) -> Reply:
        """요청 하나 — 관문 거부는 설정 오류, 연결·응답 실패·429·5xx 는 `Transient`, 그 밖 비 200 은
        `Rejected`. 200 이면 응답을 돌려준다."""
        try:
            if self.transport is None:
                self.transport = self.transmitter(self.options)
            reply = self.transport.fetch(url, method=method, json=json, form=form, bearer=token)
        except OutboundRefused as error:
            raise KitConfigError(f"Slack 호출을 관문이 거부했다: {error.reason}") from error
        except OutboundFailed as error:
            raise Transient(f"{error.stage}/{error.reason}") from error
        if reply.status == 429 or reply.status >= 500:
            raise Transient(f"HTTP {reply.status}")
        if reply.status != 200:
            raise Rejected(f"HTTP {reply.status}", code="slack_error")
        return reply

    def _call(
        self,
        method: str,
        path: str,
        *,
        token: str | None = None,
        json: JSONObject | None = None,
        form: Mapping[str, str] | None = None,
        query: Mapping[str, str] | None = None,
    ) -> JSONObject:
        """한 호출(`_fetch` 규칙). 본문은 JSON 객체, `ok:false` 는 호출한 쪽이 갈래로 푼다."""
        url = self.base + path + (f"?{urlencode(query)}" if query else "")
        reply = self._fetch(method, url, token=token, json=json, form=form)
        try:
            data = reply.json()
        except OutboundFailed as error:
            raise Transient(f"{error.stage}/{error.reason}") from error
        if not isinstance(data, dict):
            raise Rejected("응답이 JSON 객체가 아니다", code="slack_error")
        return cast(JSONObject, data)

    @staticmethod
    def _raise(data: JSONObject, *, token: bool = True) -> None:
        """`ok:false` 를 갈래 오류로. 오류 이름은 Slack 이 정한 짧은 낱말이라 그대로 적는다."""
        if data.get("ok") is True:
            return
        error = str(data.get("error", "unknown"))
        if token and error in AUTH_INVALID:
            raise NotPermitted(f"Slack 인증 무효: {error}", code="slack_auth_invalid")
        if error in CHANNEL_ERRORS:
            raise Rejected(f"Slack 채널: {error}", code="slack_channel")
        if error in ("ratelimited", "service_unavailable", "internal_error", "fatal_error"):
            raise Transient(f"Slack: {error}")
        raise Rejected(f"Slack: {error}", code="slack_error")

    # --- 인터페이스 ---

    def authorize_url(self, state: str, redirect_uri: str, scopes: Sequence[str]) -> str:
        query = urlencode(
            {
                "client_id": self.option("CLIENT_ID"),
                "scope": ",".join(scopes),
                "state": state,
                "redirect_uri": redirect_uri,
            }
        )
        return f"{self.base}{AUTHORIZE_PATH}?{query}"

    def oauth_access(self, code: str, redirect_uri: str) -> OAuthGrant:
        data = self._call("POST", OAUTH_PATH, form={"code": code, "redirect_uri": redirect_uri})
        self._raise(data, token=False)
        team = cast(Mapping[str, object], data.get("team") or {})
        user = cast(Mapping[str, object], data.get("authed_user") or {})
        name = team.get("name")
        token, team_id = data.get("access_token"), team.get("id")
        if not isinstance(token, str) or not token or not isinstance(team_id, str) or not team_id:
            raise Rejected("Slack 응답에 봇 토큰·team 이 없다", code="slack_error")
        return OAuthGrant(
            team_id=team_id,
            bot_token=token,
            bot_user_id=str(data.get("bot_user_id") or ""),
            installed_by=str(user.get("id") or ""),
            team_name=name if isinstance(name, str) else "",
        )

    def post_message(self, token: str, channel: str, text: str, blocks: Blocks) -> PostedMessage:
        body: JSONObject = {"channel": channel, "text": text}
        if blocks:
            body["blocks"] = list(blocks)
        data = self._call("POST", POST_PATH, token=token, json=body)
        self._raise(data)
        return PostedMessage(channel=str(data.get("channel") or channel), ts=str(data.get("ts")))

    def update_message(self, token: str, channel: str, ts: str, text: str, blocks: Blocks) -> None:
        body: JSONObject = {"channel": channel, "ts": ts, "text": text}
        if blocks:
            body["blocks"] = list(blocks)
        self._raise(self._call("POST", UPDATE_PATH, token=token, json=body))

    def post_ephemeral(self, token: str, channel: str, user: str, text: str) -> None:
        body: JSONObject = {"channel": channel, "user": user, "text": text}
        self._raise(self._call("POST", EPHEMERAL_PATH, token=token, json=body))

    def auth_revoke(self, token: str) -> None:
        self._raise(self._call("POST", REVOKE_PATH, token=token))

    def respond(self, url: str, text: str) -> None:
        """`response_url` 로 본인에게만 보이는 글. 주소가 Slack 것이 아니면 보내지 않는다."""
        found = response_url.problem(url)
        if found:
            raise Rejected(f"response_url 이 틀렸다: {found}", code="slack_error")
        body: JSONObject = {
            "response_type": "ephemeral",
            "replace_original": False,
            "text": text,
        }
        self._fetch("POST", url, json=body)  # 답은 JSON 이 아니라 글 `ok`

    def users_info(self, token: str, user: str) -> SlackUser:
        data = self._call("GET", USERS_PATH, token=token, query={"user": user})
        self._raise(data)
        found = cast(Mapping[str, object], data.get("user") or {})
        profile = cast(Mapping[str, object], found.get("profile") or {})
        email = profile.get("email")
        return SlackUser(
            id=str(found.get("id") or user),
            team_id=str(found.get("team_id") or ""),
            deleted=bool(found.get("deleted")),
            is_bot=bool(found.get("is_bot")),
            is_restricted=bool(found.get("is_restricted")),
            is_ultra_restricted=bool(found.get("is_ultra_restricted")),
            email=email if isinstance(email, str) and email else None,
        )

    def bot_channels(self, token: str) -> Sequence[SlackChannel]:
        found: list[SlackChannel] = []
        cursor = ""
        for _ in range(MAX_PAGES):
            query = {"types": "public_channel", "exclude_archived": "true", "limit": str(PAGE_SIZE)}
            if cursor:
                query["cursor"] = cursor
            data = self._call("GET", CONVERSATIONS_PATH, token=token, query=query)
            self._raise(data)
            for item in cast(Sequence[object], data.get("channels") or []):
                if isinstance(item, dict) and isinstance(item.get("id"), str):
                    found.append(SlackChannel(id=item["id"], name=str(item.get("name") or "")))
            meta = cast(Mapping[str, object], data.get("response_metadata") or {})
            cursor = str(meta.get("next_cursor") or "")
            if not cursor:
                return found
        raise Rejected("채널 목록이 너무 길다", code="slack_error")
