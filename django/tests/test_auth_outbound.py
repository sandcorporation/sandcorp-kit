"""`kit_auth` 바깥 호출의 관문 입구 — 소셜 전송기(FormField·bearer)·JWKS 전송기 고르기."""

import urllib.parse
from datetime import UTC, datetime

import pytest
from django.contrib.auth.models import User
from django.test import Client

from sandcorp_kit.auth.models import ExternalIdentity
from sandcorp_kit.auth.outbound import jwks_transmitter, use_network
from sandcorp_kit.auth.social import PRESETS, transmitter_for
from sandcorp_kit.auth.social import Client as SocialClient
from sandcorp_kit.auth.testing import FakeProviders
from sandcorp_kit.core.outbound import Limits, OutboundRefused
from sandcorp_kit.core.outbound.testing import FakeNetwork
from tests.social import RECORDED, clients, social_login

pytestmark = pytest.mark.django_db


def _client(name: str) -> SocialClient:
    client_id, secret = clients()[name]
    return SocialClient(PRESETS[name], client_id, secret, "https://admin.academy.test/cb")


def test_client_secret_only_on_token_request_bearer_only_on_userinfo() -> None:
    net = FakeNetwork()
    fakes = FakeProviders(RECORDED, clients(), net=net)
    user = User.objects.create_user("kim")
    ExternalIdentity.objects.create(
        user=user, provider="kakao", provider_sub="1001", linked_at=datetime.now(UTC)
    )
    with use_network(net.network):
        assert social_login(Client(), fakes, "kakao", "1001").json()["status"] == "ok"
    token, userinfo = net.calls
    assert (token.method, token.host, token.target) == ("POST", "kauth.kakao.com", "/oauth/token")
    form = urllib.parse.parse_qs(token.body.decode())
    assert form["client_secret"] == [clients()["kakao"][1]]
    assert "authorization" not in net.headers_of(0)
    assert (userinfo.method, userinfo.host) == ("GET", "kapi.kakao.com")
    assert net.headers_of(1)["authorization"].startswith("Bearer ")
    assert b"client_secret" not in userinfo.body and userinfo.body == b""


def test_bearer_to_other_origin_userinfo_is_refused_before_any_byte() -> None:
    net = FakeNetwork({"evil.example": ["93.184.215.99"]})
    net.reply("https://evil.example/v2/user/me", json={"id": 1})
    with use_network(net.network):  # 전송기는 만들 때의 Network 를 쓴다
        transmitter = transmitter_for(_client("kakao"))
    with pytest.raises(OutboundRefused) as refused:
        transmitter.fetch("https://evil.example/v2/user/me", bearer="access")
    assert refused.value.reason == "credentials"
    # 같은 출처라도 선언한 끝점이 아니면 bearer 를 싣지 않는다.
    with pytest.raises(OutboundRefused) as other_path:
        transmitter.fetch("https://kapi.kakao.com/v1/other", bearer="access")
    assert other_path.value.reason == "credentials"
    # 부른 쪽이 client_secret 을 폼에 직접 넣으면 거부.
    with pytest.raises(OutboundRefused) as smuggled:
        transmitter.fetch(
            "https://kauth.kakao.com/oauth/token", method="POST", form={"client_secret": "x"}
        )
    assert smuggled.value.reason == "credentials"
    assert net.connections == [] and net.resolved == []


def test_userinfo_resolving_to_private_address_never_connects() -> None:
    net = FakeNetwork({"kapi.kakao.com": ["192.168.0.10"]})
    FakeProviders(RECORDED, clients(), net=net)
    with use_network(net.network):
        transmitter = transmitter_for(_client("kakao"))
    with pytest.raises(OutboundRefused) as refused:
        transmitter.fetch("https://kapi.kakao.com/v2/user/me", bearer="access")
    assert refused.value.reason == "private_address"
    assert net.connections == []


def test_social_transmitter_limits_and_origins() -> None:
    transmitter = transmitter_for(_client("naver"))
    assert transmitter.limits == Limits.API and not transmitter.is_public
    assert transmitter.origins == frozenset(
        {"https://nid.naver.com:443", "https://openapi.naver.com:443"}
    )
    google = transmitter_for(_client("google"))
    assert (
        google.origins == frozenset({"https://oauth2.googleapis.com:443"}) and not google.bearer_to
    )


def test_jwks_transmitter_same_origin_is_configured_other_is_public() -> None:
    same = jwks_transmitter("https://idp.academy.test/jwks", "https://idp.academy.test")
    assert not same.is_public and same.origins == frozenset({"https://idp.academy.test:443"})
    assert same.credentials == () and same.limits == Limits.METADATA
    google = PRESETS["google"]
    other = jwks_transmitter(google.jwks_uri, google.issuers[0])
    assert other.is_public and other.limits == Limits.METADATA
    assert jwks_transmitter("https://idp.academy.test/jwks", "not a url").is_public
