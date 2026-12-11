"""Anthropic workload identity federation — 가짜 Anthropic·가짜 발급자(관문 `FakeNetwork`)로만.

실계정 시험은 없다(spec/modules/ai.md 「FEDERATION」 실계정 미확인).
"""

from __future__ import annotations

import json
import logging
import threading
import urllib.parse
from collections.abc import Iterator, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from django.test import override_settings

from sandcorp_kit.ai import checks, federation
from sandcorp_kit.ai.llm import LlmRequest, Message, ProviderError
from sandcorp_kit.ai.providers import AnthropicProvider
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.ext import AccountRef, HealthStatus
from sandcorp_kit.core.ext.testing import accounts
from sandcorp_kit.core.outbound.testing import FakeNetwork, FakeReply
from sandcorp_kit.core.outbound.wire import Request
from tests.fake_http import PUBLIC_IP

START = datetime(2026, 3, 10, 1, 0, tzinfo=UTC)
REQUEST = LlmRequest("m", "sys", [Message("user", "hi")], 50)
ACCOUNT = AccountRef("ai.provider", "anthropic", "default", "anthropic-test")
EXCHANGE = "https://api.anthropic.com/v1/oauth/token"
MESSAGES = "https://api.anthropic.com/v1/messages"
MODELS = "https://api.anthropic.com/v1/models"
IDP = "https://idp.example/oauth/token"
SECRET = "client-secret-xyz"
OK_BODY = {
    "content": [{"type": "text", "text": "ok"}],
    "usage": {"input_tokens": 1, "output_tokens": 1},
    "model": "m",
    "stop_reason": "end_turn",
}


@pytest.fixture(autouse=True)
def _fresh() -> Iterator[FixedClock]:
    federation.reset()
    clock = FixedClock(START)
    with use_clock(clock):
        yield clock
    federation.reset()


def fed(identity: Mapping[str, object], **more: object) -> dict[str, object]:
    return {
        "FEDERATION": {
            "RULE_ID": "fdrl_rule",
            "ORGANIZATION_ID": "11111111-2222-3333-4444-555555555555",
            "IDENTITY": identity,
            **more,
        }
    }


OIDC: dict[str, object] = {
    "KIND": "oidc_client_credentials",
    "TOKEN_URL": IDP,
    "CLIENT_ID": "client-1",
    "CLIENT_SECRET": SECRET,
}


class World:
    """가짜 Anthropic(교환·messages·models)과 가짜 발급자 하나."""

    def __init__(self) -> None:
        self.net = FakeNetwork({"api.anthropic.com": [PUBLIC_IP], "idp.example": [PUBLIC_IP]})
        self.exchanges: list[dict[str, Any]] = []
        self.exchange_headers: list[dict[str, str]] = []
        self.exchange_status = 200
        self.expires_in: float = 3600
        self.valid: set[str] = set()
        self.issued = 0
        self.messages: list[dict[str, str]] = []
        self.models: list[dict[str, str]] = []
        self.message_status: int | None = None  # 정하면 인증과 상관없이 그 상태로 답한다
        self.idp_requests: list[tuple[dict[str, str], dict[str, str]]] = []
        self.idp_status = 200
        self.jwts = 0
        self.net.route(EXCHANGE, self._exchange)
        self.net.route(MESSAGES, self._messages)
        self.net.route(MODELS, self._models)
        self.net.route(IDP, self._idp)

    def _exchange(self, request: Request) -> FakeReply:
        self.exchanges.append(json.loads(request.body))
        self.exchange_headers.append({k.lower(): v for k, v in request.headers})
        if self.exchange_status != 200:
            error = {"type": "error", "error": {"type": "authentication_error", "message": "x"}}
            return FakeReply(self.exchange_status, body=json.dumps(error).encode())
        self.issued += 1
        token = f"sk-ant-oat01-{self.issued}"
        self.valid.add(token)
        body = {
            "access_token": token,
            "token_type": "Bearer",
            "expires_in": self.expires_in,
            "scope": "workspace:developer",
        }
        return FakeReply(200, body=json.dumps(body).encode())

    def _authorized(self, request: Request, log: list[dict[str, str]]) -> FakeReply:
        headers = {k.lower(): v for k, v in request.headers}
        log.append(headers)
        if self.message_status is not None:
            return FakeReply(self.message_status, body=b'{"error": {"message": "boom"}}')
        if headers.get("authorization", "").removeprefix("Bearer ") not in self.valid:
            body = {"type": "error", "error": {"type": "authentication_error", "message": "no"}}
            return FakeReply(401, body=json.dumps(body).encode())
        return FakeReply(200, body=json.dumps(OK_BODY).encode())

    def _messages(self, request: Request) -> FakeReply:
        return self._authorized(request, self.messages)

    def _models(self, request: Request) -> FakeReply:
        return self._authorized(request, self.models)

    def _idp(self, request: Request) -> FakeReply:
        headers = {k.lower(): v for k, v in request.headers}
        form = dict(urllib.parse.parse_qsl(request.body.decode()))
        self.idp_requests.append((headers, form))
        if self.idp_status != 200:
            return FakeReply(self.idp_status, body=b'{"error": "invalid_client"}')
        self.jwts += 1
        token = f"eyJhbGciOiJSUzI1NiJ9.payload{self.jwts}.sig{self.jwts}"
        return FakeReply(200, body=json.dumps({"access_token": token}).encode())

    def provider(self, options: Mapping[str, object]) -> AnthropicProvider:
        provider = AnthropicProvider(dict(options), account=ACCOUNT)
        provider.network = self.net.network
        return provider

    def everything_sent(self) -> str:
        """Anthropic 으로 나간 모든 요청(머리·본문)을 한 글로."""
        return " ".join(
            f"{call.headers} {call.body!r}" for call in self.net.calls if call.host != "idp.example"
        )


@pytest.fixture
def world() -> World:
    return World()


def jwt_file(tmp_path: Path, text: str = "aaa.bbb.ccc") -> Path:
    path = tmp_path / "token"
    path.write_text(text)
    return path


def file_options(path: Path, **more: object) -> dict[str, object]:
    return fed({"KIND": "file", "PATH": str(path)}, **more)


# ── 교환·호출 ─────────────────────────────────────────────────────────


def test_exchange_then_messages_with_bearer(world: World, tmp_path: Path) -> None:
    options = file_options(
        jwt_file(tmp_path, "h.p1.s1"), SERVICE_ACCOUNT_ID="svac_1", WORKSPACE_ID="wrkspc_1"
    )
    answer = world.provider(options).complete(REQUEST)
    assert answer.text == "ok"
    assert world.exchanges == [
        {
            "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
            "assertion": "h.p1.s1",
            "federation_rule_id": "fdrl_rule",
            "organization_id": "11111111-2222-3333-4444-555555555555",
            "service_account_id": "svac_1",
            "workspace_id": "wrkspc_1",
        }
    ]
    exchange = world.exchange_headers[0]
    assert exchange["content-type"] == "application/json"
    assert not {"authorization", "x-api-key", "anthropic-version"} & exchange.keys()
    sent = world.messages[0]
    assert sent["authorization"] == "Bearer sk-ant-oat01-1"
    assert sent["anthropic-version"] == "2023-06-01"
    assert "x-api-key" not in sent


def test_optional_ids_are_left_out(world: World, tmp_path: Path) -> None:
    world.provider(file_options(jwt_file(tmp_path))).complete(REQUEST)
    assert {"service_account_id", "workspace_id"}.isdisjoint(world.exchanges[0])


def test_token_is_cached_per_account(world: World, tmp_path: Path) -> None:
    options = file_options(jwt_file(tmp_path))
    world.provider(options).complete(REQUEST)
    world.provider(options).complete(REQUEST)  # 새 인스턴스도 같은 계정의 캐시를 쓴다
    assert (len(world.exchanges), len(world.messages)) == (1, 2)
    other = AnthropicProvider(
        dict(options), account=AccountRef("ai.provider", "anthropic", "b", "b")
    )
    other.network = world.net.network
    other.complete(REQUEST)  # 다른 계정(별칭)은 따로 교환
    assert len(world.exchanges) == 2


def test_refreshes_120_seconds_before_expiry(
    world: World, tmp_path: Path, _fresh: FixedClock
) -> None:
    provider = world.provider(file_options(jwt_file(tmp_path)))
    provider.complete(REQUEST)
    _fresh.advance(3600 - 121)
    provider.complete(REQUEST)
    assert len(world.exchanges) == 1
    _fresh.advance(2)  # 만료 119초 전
    provider.complete(REQUEST)
    assert len(world.exchanges) == 2
    assert world.messages[-1]["authorization"] == "Bearer sk-ant-oat01-2"


def test_short_lifetime_refreshes_at_half(world: World, tmp_path: Path, _fresh: FixedClock) -> None:
    world.expires_in = 200  # 240초 미만 — 절반 지점
    provider = world.provider(file_options(jwt_file(tmp_path)))
    provider.complete(REQUEST)
    _fresh.advance(99)
    provider.complete(REQUEST)
    assert len(world.exchanges) == 1
    _fresh.advance(2)
    provider.complete(REQUEST)
    assert len(world.exchanges) == 2


def test_401_re_exchanges_and_resends_once(world: World, tmp_path: Path) -> None:
    provider = world.provider(file_options(jwt_file(tmp_path)))
    provider.complete(REQUEST)
    world.valid.clear()  # 서버가 토큰을 거둔다
    assert provider.complete(REQUEST).text == "ok"
    assert len(world.exchanges) == 2
    assert [m["authorization"] for m in world.messages] == [
        "Bearer sk-ant-oat01-1",
        "Bearer sk-ant-oat01-1",  # 거부된 시도
        "Bearer sk-ant-oat01-2",
    ]


def test_second_401_is_an_error(world: World, tmp_path: Path) -> None:
    world.valid.clear()
    world.exchange_status = 200
    provider = world.provider(file_options(jwt_file(tmp_path)))
    # 교환은 되지만 서버는 그 토큰을 받지 않는다
    original = world._exchange

    def never_valid(request: Request) -> FakeReply:
        reply = original(request)
        world.valid.clear()
        return reply

    world.net.route(EXCHANGE, never_valid)
    with pytest.raises(ProviderError) as caught:
        provider.complete(REQUEST)
    assert (caught.value.answered, caught.value.status) == (True, 401)
    assert (len(world.exchanges), len(world.messages)) == (2, 2)  # 세 번째 전송 없음


@pytest.mark.parametrize("status", [400, 403, 429, 500, 529])
def test_other_statuses_are_not_resent(world: World, tmp_path: Path, status: int) -> None:
    world.message_status = status
    provider = world.provider(file_options(jwt_file(tmp_path)))
    with pytest.raises(ProviderError) as caught:
        provider.complete(REQUEST)
    assert caught.value.status == status
    assert (len(world.exchanges), len(world.messages)) == (1, 1)


def test_exchange_rejection_is_unanswered_and_sends_nothing(world: World, tmp_path: Path) -> None:
    world.exchange_status = 401
    provider = world.provider(file_options(jwt_file(tmp_path, "h.secretjwt.s")))
    with pytest.raises(ProviderError) as caught:
        provider.complete(REQUEST)
    error = caught.value
    assert (error.answered, error.uncertain) == (False, False)
    assert "401" in str(error) and "authentication_error" in str(error)
    assert world.messages == []
    assert "secretjwt" not in str(error)


def test_exchange_after_401_failing_stays_unanswered(world: World, tmp_path: Path) -> None:
    provider = world.provider(file_options(jwt_file(tmp_path)))
    provider.complete(REQUEST)
    world.valid.clear()
    world.exchange_status = 401
    with pytest.raises(ProviderError) as caught:
        provider.complete(REQUEST)
    assert (caught.value.answered, caught.value.uncertain) == (False, False)
    assert len(world.messages) == 2  # 거부된 시도까지만


@pytest.mark.parametrize(
    "body",
    [b"not json", b"[]", b'{"token_type":"Bearer"}', b'{"access_token":"t","token_type":"mac"}'],
)
def test_bad_exchange_answer_is_unanswered(world: World, tmp_path: Path, body: bytes) -> None:
    world.net.route(EXCHANGE, lambda request: FakeReply(200, body=body))
    with pytest.raises(ProviderError) as caught:
        world.provider(file_options(jwt_file(tmp_path))).complete(REQUEST)
    assert caught.value.answered is False
    assert world.messages == []


def test_concurrent_calls_exchange_once(world: World, tmp_path: Path) -> None:
    options = file_options(jwt_file(tmp_path))
    start = threading.Barrier(6)
    failures: list[BaseException] = []

    def call() -> None:
        try:
            provider = world.provider(options)
            start.wait(5)
            provider.complete(REQUEST)
        except BaseException as error:
            failures.append(error)

    threads = [threading.Thread(target=call) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
    assert failures == []
    assert (len(world.exchanges), len(world.messages)) == (1, 6)


# ── health ───────────────────────────────────────────────────────────


def test_health_uses_bearer_and_retries_401_once(world: World, tmp_path: Path) -> None:
    provider = world.provider(file_options(jwt_file(tmp_path)))
    assert provider.health().status is HealthStatus.OK
    sent = world.models[0]
    assert sent["authorization"] == "Bearer sk-ant-oat01-1"
    assert sent["anthropic-version"] == "2023-06-01"
    assert "x-api-key" not in sent
    world.valid.clear()
    assert provider.health().status is HealthStatus.OK
    assert (len(world.exchanges), len(world.models)) == (2, 3)


def test_health_down_when_exchange_fails(world: World, tmp_path: Path) -> None:
    world.exchange_status = 401
    health = AnthropicProvider.health(world.provider(file_options(jwt_file(tmp_path))))
    assert health.status is HealthStatus.DOWN
    assert world.models == []


# ── 신원 공급자 ───────────────────────────────────────────────────────


def test_oidc_gets_a_fresh_jwt_per_exchange(world: World, _fresh: FixedClock) -> None:
    options = fed({**OIDC, "RESOURCE": "https://api.anthropic.com", "SCOPE": "openid"})
    provider = world.provider(options)
    provider.complete(REQUEST)
    _fresh.advance(3600)
    provider.complete(REQUEST)
    assert [e["assertion"] for e in world.exchanges] == [
        "eyJhbGciOiJSUzI1NiJ9.payload1.sig1",
        "eyJhbGciOiJSUzI1NiJ9.payload2.sig2",
    ]
    _, form = world.idp_requests[0]
    assert form == {
        "grant_type": "client_credentials",
        "client_id": "client-1",
        "client_secret": SECRET,
        "resource": "https://api.anthropic.com",
        "scope": "openid",
    }
    headers = world.idp_requests[0][0]
    assert headers["content-type"] == "application/x-www-form-urlencoded"
    assert "authorization" not in headers


def test_client_secret_reaches_only_the_issuer(world: World) -> None:
    provider = world.provider(fed(OIDC))
    provider.complete(REQUEST)
    assert SECRET not in world.everything_sent()
    assert {call.host for call in world.net.calls} == {"api.anthropic.com", "idp.example"}


def test_issuer_rejection_is_unanswered_without_secrets(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    world.idp_status = 401
    provider = world.provider(fed(OIDC))
    with caplog.at_level(logging.DEBUG), pytest.raises(ProviderError) as caught:
        provider.complete(REQUEST)
    assert (caught.value.answered, caught.value.uncertain) == (False, False)
    assert SECRET not in str(caught.value) and SECRET not in caplog.text
    assert world.exchanges == [] and world.messages == []


@pytest.mark.parametrize("answer", [b"{}", b"nope", b'{"access_token": "opaque"}'])
def test_issuer_answer_must_hold_a_jwt(world: World, answer: bytes) -> None:
    world.net.route(IDP, lambda request: FakeReply(200, body=answer))
    with pytest.raises(ProviderError) as caught:
        world.provider(fed(OIDC)).complete(REQUEST)
    assert caught.value.answered is False
    assert "opaque" not in str(caught.value)


def test_file_identity_is_read_on_each_exchange(
    world: World, tmp_path: Path, _fresh: FixedClock
) -> None:
    path = jwt_file(tmp_path, "a.one.x\n")
    provider = world.provider(file_options(path))
    provider.complete(REQUEST)
    path.write_text("a.two.x")
    _fresh.advance(3600)
    provider.complete(REQUEST)
    assert [e["assertion"] for e in world.exchanges] == ["a.one.x", "a.two.x"]


def test_file_identity_unreadable_or_not_a_jwt(world: World, tmp_path: Path) -> None:
    with pytest.raises(ProviderError) as missing:
        world.provider(file_options(tmp_path / "none")).complete(REQUEST)
    assert missing.value.answered is False
    with pytest.raises(ProviderError) as bad:
        world.provider(file_options(jwt_file(tmp_path, "not-a-jwt-xyz"))).complete(REQUEST)
    assert "not-a-jwt-xyz" not in str(bad.value)
    assert world.exchanges == []


def test_dotted_kind_is_accepted(world: World, tmp_path: Path) -> None:
    options = fed(
        {"KIND": "sandcorp_kit.ai.federation.FileIdentity", "PATH": str(jwt_file(tmp_path))}
    )
    world.provider(options).complete(REQUEST)
    assert len(world.exchanges) == 1


# ── 관문(OUTBOUND.ALLOW) ──────────────────────────────────────────────


def test_issuer_outside_the_allow_list_is_refused(world: World) -> None:
    world.net.add_host("idp.internal", ["10.0.0.7"])
    world.net.route("https://idp.internal/oauth/token", world._idp)
    options = fed({**OIDC, "TOKEN_URL": "https://idp.internal/oauth/token"})
    with pytest.raises(ProviderError) as caught:
        world.provider(options).complete(REQUEST)
    assert caught.value.answered is False and "관문 거부" in str(caught.value)
    assert world.idp_requests == []
    with override_settings(SANDCORP_KIT={"OUTBOUND": {"ALLOW": ["https://idp.internal"]}}):
        assert world.provider(options).complete(REQUEST).text == "ok"
    assert len(world.idp_requests) == 1


def test_anthropic_token_url_outside_the_allow_list_is_refused(
    world: World, tmp_path: Path
) -> None:
    world.net.add_host("auth.internal", ["10.0.0.8"])
    world.net.route("https://auth.internal/v1/oauth/token", world._exchange)
    options = file_options(jwt_file(tmp_path), TOKEN_URL="https://auth.internal/v1/oauth/token")
    with pytest.raises(ProviderError) as caught:
        world.provider(options).complete(REQUEST)
    assert caught.value.answered is False and "관문 거부" in str(caught.value)
    assert world.exchanges == []
    with override_settings(SANDCORP_KIT={"OUTBOUND": {"ALLOW": ["https://auth.internal"]}}):
        assert world.provider(options).complete(REQUEST).text == "ok"
    assert len(world.exchanges) == 1


def test_messages_go_only_to_the_base_url_origin(world: World, tmp_path: Path) -> None:
    """액세스 토큰은 끝점(messages POST·models GET)에만 — 교환 요청에는 실리지 않는다."""
    world.provider(file_options(jwt_file(tmp_path))).complete(REQUEST)
    assert "authorization" not in world.exchange_headers[0]


# ── 비밀은 어디에도 ───────────────────────────────────────────────────


def test_no_secret_in_errors_logs_or_repr(
    world: World, caplog: pytest.LogCaptureFixture, tmp_path: Path
) -> None:
    secrets = [SECRET, "sk-ant-oat01-1", "eyJhbGciOiJSUzI1NiJ9.payload1.sig1"]
    provider = world.provider(fed(OIDC))
    with caplog.at_level(logging.DEBUG):
        provider.complete(REQUEST)
        shown = [repr(provider), repr(provider._session()), repr(provider.transport)]
        shown.append(repr(federation._cache))
        world.valid.clear()
        world.message_status = 500
        with pytest.raises(ProviderError) as caught:
            provider.complete(REQUEST)
        shown.append(str(caught.value))
        world.exchange_status = 401
        world.message_status = None
        with pytest.raises(ProviderError) as failed:
            provider.complete(REQUEST)
        shown.append(str(failed.value))
    text = " ".join(shown) + caplog.text
    assert [s for s in secrets if s in text] == []


# ── 시작 검사 kit_ai.E004 ─────────────────────────────────────────────


def check(options: Mapping[str, object]) -> list[str]:
    kit = {"ADAPTERS": accounts("ai.provider", {"anthropic": options})}
    with override_settings(SANDCORP_KIT=kit):
        return [f"{e.id}:{e.msg}" for e in checks.check_anthropic_credentials(None)]


def test_check_passes_good_configs(tmp_path: Path) -> None:
    assert check({"API_KEY": "k"}) == []
    assert check({}) == []
    assert check(fed(OIDC)) == []
    assert check(file_options(jwt_file(tmp_path), WORKSPACE_ID="wrkspc_1")) == []
    assert check(fed({"KIND": "sandcorp_kit.ai.federation.FileIdentity", "PATH": "/x"})) == []


def test_check_refuses_both_api_key_and_federation() -> None:
    found = check({"API_KEY": "k", **fed(OIDC)})
    assert len(found) == 1 and found[0].startswith("kit_ai.E004:") and "하나만" in found[0]


@pytest.mark.parametrize(
    ("options", "word"),
    [
        ({"FEDERATION": "x"}, "사전"),
        ({"FEDERATION": {"ORGANIZATION_ID": "o", "IDENTITY": OIDC}}, "RULE_ID"),
        ({"FEDERATION": {"RULE_ID": "r", "IDENTITY": OIDC}}, "ORGANIZATION_ID"),
        ({"FEDERATION": {"RULE_ID": "r", "ORGANIZATION_ID": "o"}}, "IDENTITY"),
        (fed({"PATH": "/x"}), "KIND"),
        (fed({"KIND": "pigeon"}), "pigeon"),
        (fed({"KIND": "no.such.Module"}), "no.such.Module"),
        (fed({k: v for k, v in OIDC.items() if k != "CLIENT_SECRET"}), "CLIENT_SECRET"),
        (fed({"KIND": "oidc_client_credentials", "TOKEN_URL": "ftp://x"}), "CLIENT_ID"),
        (fed({"KIND": "file"}), "PATH"),
        (fed(OIDC, TOKEN_URL="not a url"), "TOKEN_URL"),
    ],
)
def test_check_refuses_bad_federation(options: dict[str, object], word: str) -> None:
    found = check(options)
    assert found and all(line.startswith("kit_ai.E004:") for line in found)
    assert any(word in line for line in found)
    assert SECRET not in " ".join(found)


def test_bad_federation_fails_at_call_time_without_values(world: World) -> None:
    from sandcorp_kit.core.errors import KitConfigError

    provider = world.provider({"API_KEY": SECRET, **fed(OIDC)})
    with pytest.raises(KitConfigError) as caught:
        provider.complete(REQUEST)
    assert SECRET not in str(caught.value)
    assert world.net.calls == []


# ── API 키 방식은 그대로 ──────────────────────────────────────────────


def test_api_key_mode_is_unchanged(world: World) -> None:
    world.valid.add("k-test")
    provider = world.provider({"API_KEY": "k-test"})
    world.net.route(MESSAGES, lambda request: world._authorized(request, world.messages))
    world.message_status = None
    # x-api-key 로 보내고 교환은 없다(가짜 서버는 Bearer 만 받으므로 401 — 재전송도 없다)
    with pytest.raises(ProviderError) as caught:
        provider.complete(REQUEST)
    assert caught.value.status == 401
    assert len(world.messages) == 1 and world.messages[0]["x-api-key"] == "k-test"
    assert "authorization" not in world.messages[0] and world.exchanges == []
