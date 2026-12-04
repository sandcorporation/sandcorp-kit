"""관문 `core.outbound` — 주소 벡터·전송기·비밀 주입·리다이렉트·마감·해석 풀(실네트워크 없음).

실소켓 시험은 `test_core_outbound_socket.py`.
"""

from __future__ import annotations

import threading
import time
import urllib.parse

import pytest
from django.test import override_settings

from sandcorp_kit.core.errors import KitConfigError, Transient
from sandcorp_kit.core.outbound import (
    FormField,
    Header,
    Limits,
    Network,
    OutboundFailed,
    OutboundRefused,
    ResolverPool,
    Signer,
    Target,
    check,
    parse,
    public,
)
from sandcorp_kit.core.outbound.testing import FakeNetwork
from tests.vectors import Case, cases, load

VECTOR = load("core/outbound-addresses.json")
API = "https://api.example"
PUBLIC_IP = "93.184.215.14"


@pytest.mark.parametrize("case", cases(VECTOR, {"answer", "url"}))
def test_address_vector(case: Case) -> None:
    expect = case["expect"]
    if "answer" in case:
        try:
            check(case["answer"])
        except OutboundRefused as refused:
            assert not expect["allowed"]
            assert refused.reason == expect["reason"] != "dns"
        except OutboundFailed as failed:  # 빈 답 — 거부가 아니라 해석 실패
            assert not expect["allowed"]
            assert (failed.stage, failed.effect, failed.reason) == ("resolve", "none", "dns")
            assert expect["reason"] == "dns"
        else:
            assert expect["allowed"]
        return
    try:
        url = parse(case["url"])
    except OutboundRefused as refused:
        assert refused.reason == expect["reason"]
    else:
        assert expect["reason"] is None
        assert url.origin == expect["origin"]


def _net(**dns: list[str] | None) -> FakeNetwork:
    return FakeNetwork(
        {"api.example": [PUBLIC_IP], **{k.replace("_", "."): v for k, v in dns.items()}}
    )


# --- 주소 ---


def test_private_resolution_never_connects() -> None:
    net = _net(evil_example=["10.0.0.1"])
    net.reply("https://evil.example/x", ip="10.0.0.1")
    with pytest.raises(OutboundRefused) as refused:
        net.public().fetch("https://evil.example/x")
    assert refused.value.reason == "private_address"
    assert refused.value.code == "outbound_refused"
    assert net.connections == []


def test_rebinding_connects_once_to_first_answer() -> None:
    net = _net()
    net.answers("rebind.example", [PUBLIC_IP], ["127.0.0.1"])
    net.reply("https://rebind.example/x", ip=PUBLIC_IP)
    assert net.public().fetch("https://rebind.example/x").status == 200
    assert net.resolved == ["rebind.example"]
    assert net.connections == [PUBLIC_IP]


def test_dns_failure_is_transient_not_refused() -> None:
    """해석 실패(EAI_AGAIN 등)는 거부가 아니라 요청 바이트 0 의 실패 — 다시 해도 된다."""
    with pytest.raises(OutboundFailed) as failed:
        _net(gone_example=None).public().fetch("https://gone.example/")
    assert (failed.value.stage, failed.value.effect, failed.value.reason) == (
        "resolve",
        "none",
        "dns",
    )
    assert isinstance(failed.value, Transient)


def test_public_requires_https_and_443() -> None:
    net = _net()
    for url, reason in [("http://api.example/", "scheme"), ("https://api.example:8443/", "port")]:
        with pytest.raises(OutboundRefused) as refused:
            net.public().fetch(url)
        assert refused.value.reason == reason
    assert net.connections == []


def test_allow_list_admits_private_http_origin_only() -> None:
    net = FakeNetwork({"issuer.local": ["10.0.0.5"]})
    net.reply("http://issuer.local:8080/jwks", ip="10.0.0.5", json={"keys": []})
    t = net.configured("issuer", origins=["http://issuer.local:8080"])
    with pytest.raises(OutboundRefused) as refused:
        t.fetch("http://issuer.local:8080/jwks")
    assert refused.value.reason == "scheme"
    with override_settings(SANDCORP_KIT={"OUTBOUND": {"ALLOW": ["http://issuer.local:8080"]}}):
        assert t.fetch("http://issuer.local:8080/jwks").json() == {"keys": []}
        with pytest.raises(OutboundRefused) as other:  # 다른 포트는 허용 목록 밖
            net.public().fetch("https://issuer.local/jwks")
    assert other.value.reason == "private_address"


def test_allow_list_does_not_apply_to_public() -> None:
    """ALLOW 는 배포 설정 출처(`configured`)에만 — 바깥 입력 주소(`public`)에는 걸리지 않는다."""
    net = FakeNetwork({"issuer.local": ["10.0.0.5"]})
    net.reply("https://issuer.local/jwks", ip="10.0.0.5", json={"keys": []})
    net.reply("http://issuer.local:8080/jwks", ip="10.0.0.5", json={"keys": []})
    allow = ["https://issuer.local", "http://issuer.local:8080"]
    with override_settings(SANDCORP_KIT={"OUTBOUND": {"ALLOW": allow}}):
        with pytest.raises(OutboundRefused) as private:
            net.public().fetch("https://issuer.local/jwks")
        with pytest.raises(OutboundRefused) as http:
            net.public().fetch("http://issuer.local:8080/jwks")
    assert (private.value.reason, http.value.reason) == ("private_address", "scheme")
    assert net.calls == []


def test_public_redirect_into_allow_list_is_refused() -> None:
    """302 로 허용 목록 출처를 가리켜도 `public` 은 허용 목록을 보지 않는다."""
    net = _net(issuer_local=["10.0.0.5"])
    net.reply(
        "https://api.example/start", status=302, headers={"Location": "https://issuer.local/x"}
    )
    net.reply("https://issuer.local/x", ip="10.0.0.5")
    allow = {"OUTBOUND": {"ALLOW": ["https://issuer.local"]}}
    with override_settings(SANDCORP_KIT=allow), pytest.raises(OutboundFailed) as failed:
        net.public().fetch("https://api.example/start")
    assert (failed.value.stage, failed.value.reason) == ("redirect", "private_address")
    assert len(net.calls) == 1


def test_configured_refuses_other_origin() -> None:
    net = _net(other_example=[PUBLIC_IP])
    with pytest.raises(OutboundRefused) as refused:
        net.configured("svc", origins=[API]).fetch("https://other.example/x")
    assert refused.value.reason == "origin"
    assert net.connections == []


# --- 비밀 ---


def _secret_net() -> tuple[FakeNetwork, list[tuple[str, str, bytes]]]:
    net = _net()
    for path in ("/token", "/userinfo", "/other", "/v1/messages"):
        net.reply(f"{API}{path}", json={"ok": True})
    signed: list[tuple[str, str, bytes]] = []
    return net, signed


def test_each_secret_goes_only_to_its_target() -> None:
    net, signed = _secret_net()

    def sign(method: str, path: str, body: bytes) -> dict[str, str]:
        signed.append((method, path, body))
        return {"Authorization": f"HMAC {len(signed)}"}

    t = net.configured(
        "svc",
        origins=[API],
        credentials=[
            Header("x-api-key", "K", to=Target(API, "POST", "/v1/messages")),
            FormField("client_secret", "S", to=Target(API, "POST", "/token")),
            Signer(sign, to=Target(API, "POST", "/other")),
        ],
        bearer_to=[Target(API, "GET", "/userinfo")],
    )
    t.fetch(f"{API}/v1/messages", method="POST", json={"q": 1})
    t.fetch(f"{API}/token", method="POST", form={"code": "c"})
    t.fetch(f"{API}/userinfo", bearer="TOKEN")
    t.fetch(f"{API}/other", method="POST", body=b"x")
    t.fetch(f"{API}/v1/messages?page=2", method="GET")  # 같은 경로, 다른 메서드 → 비밀 0
    head = [net.headers_of(i) for i in range(5)]
    assert head[0]["x-api-key"] == "K" and "authorization" not in head[0]
    assert b"client_secret" not in net.calls[0].body
    assert urllib.parse.parse_qs(net.calls[1].body.decode()) == {
        "code": ["c"],
        "client_secret": ["S"],
    }
    assert "x-api-key" not in head[1] and "authorization" not in head[1]
    assert head[2]["authorization"] == "Bearer TOKEN" and b"client_secret" not in net.calls[2].body
    assert head[3]["authorization"] == "HMAC 1" and signed == [("POST", "/other", b"x")]
    assert "x-api-key" not in head[4] and "authorization" not in head[4]
    assert all(h["accept-encoding"] == "identity" for h in head)


def test_caller_cannot_place_secret_names() -> None:
    net, _ = _secret_net()
    t = net.configured(
        "svc",
        origins=[API],
        credentials=[
            Header("x-api-key", "K", to=Target(API, "POST", "/v1/messages")),
            FormField("client_secret", "S", to=Target(API, "POST", "/token")),
        ],
    )
    attempts = [
        {"headers": {"X-Api-Key": "mine"}},
        {"headers": {"Authorization": "Bearer x"}},
        {"headers": {"Cookie": "a=b"}},
        {"form": {"client_secret": "mine"}},
        {"json": {"client_secret": "mine"}},
    ]
    for kwargs in attempts:
        with pytest.raises(OutboundRefused) as refused:
            t.fetch(f"{API}/token", method="POST", **kwargs)  # type: ignore[arg-type]
        assert refused.value.reason == "credentials"
    assert net.connections == []


def test_bearer_outside_its_target_is_refused() -> None:
    net, _ = _secret_net()
    net.reply("https://other.example/userinfo", ip=PUBLIC_IP)
    t = net.configured("social", origins=[API], bearer_to=[Target(API, "GET", "/userinfo")])
    for url in (f"{API}/other", "https://other.example/userinfo"):  # 다른 경로·다른 출처
        with pytest.raises(OutboundRefused) as refused:
            t.fetch(url, bearer="TOKEN")
        assert refused.value.reason == "credentials"
    with pytest.raises(OutboundRefused) as public_bearer:
        net.public().fetch(f"{API}/userinfo", bearer="TOKEN")
    assert public_bearer.value.reason == "credentials"
    assert net.connections == []


def test_secret_target_outside_origins_is_config_error() -> None:
    with pytest.raises(KitConfigError):
        _net().configured(
            "svc",
            origins=[API],
            credentials=[Header("k", "v", to=Target("https://x.example", "GET", "/"))],
        )


def test_secret_values_stay_out_of_repr() -> None:
    header = Header("x-api-key", "TOP-SECRET", to=Target(API, "POST", "/v1"))
    assert "TOP-SECRET" not in repr(header)


# --- 리다이렉트 ---


def test_public_get_follows_redirect_and_rechecks_each_hop() -> None:
    net = _net(cdn_example=[PUBLIC_IP], internal_example=["192.168.0.10"])
    net.reply(f"{API}/a", status=302, headers={"Location": "https://cdn.example/b"})
    net.reply("https://cdn.example/b", json={"ok": 1})
    assert net.public().fetch(f"{API}/a").url == "https://cdn.example/b"
    net.reply(f"{API}/c", status=302, headers={"Location": "https://internal.example/meta"})
    with pytest.raises(OutboundFailed) as failed:
        net.public().fetch(f"{API}/c")
    assert (failed.value.stage, failed.value.effect, failed.value.reason) == (
        "redirect",
        "possible",
        "private_address",
    )
    assert "192.168.0.10" not in net.connections


def test_redirects_beyond_limit_or_for_post_and_configured_are_returned() -> None:
    net = _net()
    net.reply(f"{API}/loop", status=302, headers={"Location": f"{API}/loop"})
    assert net.public(Limits.METADATA).fetch(f"{API}/loop").status == 302
    assert len(net.calls) == 4  # 처음 + 리다이렉트 3
    assert net.public().fetch(f"{API}/loop", method="POST", json={}).status == 302
    assert net.configured("svc", origins=[API]).fetch(f"{API}/loop").status == 302
    assert len(net.calls) == 6


# --- 실패 단계·효과 ---


@pytest.mark.parametrize(
    ("fail", "effect"),
    [
        ("connect", "none"),
        ("tls", "none"),
        ("send", "possible"),
        ("headers", "possible"),
        ("body", "possible"),
    ],
)
def test_stage_sets_effect(fail: str, effect: str) -> None:
    net = _net()
    net.reply(f"{API}/x", fail=fail)  # type: ignore[arg-type]
    with pytest.raises(OutboundFailed) as failed:
        net.configured("svc", origins=[API]).fetch(f"{API}/x", method="POST", json={})
    assert (failed.value.stage, failed.value.effect) == (fail, effect)
    assert failed.value.code == "outbound_failed" and failed.value.status == 503


def test_trickle_beyond_total_deadline_is_possible_timeout() -> None:
    net = _net()
    net.reply(f"{API}/slow", seconds=5.5)
    with pytest.raises(OutboundFailed) as failed:
        net.public().fetch(f"{API}/slow")
    assert (failed.value.stage, failed.value.effect, failed.value.reason) == (
        "body",
        "possible",
        "timeout",
    )


def test_compressed_reply_is_refused_after_bytes() -> None:
    net = _net()
    net.reply(f"{API}/gz", headers={"Content-Encoding": "gzip"}, body=b"\x1f\x8b")
    with pytest.raises(OutboundFailed) as failed:
        net.public().fetch(f"{API}/gz")
    assert (failed.value.stage, failed.value.effect, failed.value.reason) == (
        "decode",
        "possible",
        "encoding",
    )


def test_body_over_limit_and_bad_json() -> None:
    net = _net()
    net.reply(f"{API}/big", body=b" " * (64 * 1024 + 1))
    net.reply(f"{API}/bad", body=b"{nope")
    with pytest.raises(OutboundFailed) as big:
        net.public().fetch(f"{API}/big")
    assert (big.value.stage, big.value.reason) == ("body", "too_large")
    with pytest.raises(OutboundFailed) as bad:
        net.public().fetch(f"{API}/bad").json()
    assert (bad.value.stage, bad.value.effect) == ("decode", "possible")


# --- 해석 마감·풀 ---


def test_slow_resolution_is_cut_at_deadline() -> None:
    release = threading.Event()

    def stuck(host: str, port: int) -> list[str]:
        release.wait(5)
        return [PUBLIC_IP]

    network = Network(resolver=stuck, pool=ResolverPool(2, 2))
    started = time.monotonic()
    try:
        with pytest.raises(OutboundFailed) as failed:
            public(Limits(0.1, 0.15, 1024), network=network).fetch(f"{API}/")
    finally:
        release.set()
    assert (failed.value.stage, failed.value.effect, failed.value.reason) == (
        "resolve",
        "none",
        "timeout",
    )
    assert time.monotonic() - started < 1.0


def test_resolver_pool_saturates_then_recovers() -> None:
    release = threading.Event()
    gate = threading.Event()

    def resolver(host: str, port: int) -> list[str]:
        if not gate.is_set():
            release.wait(5)
        return ["10.0.0.1"]

    pool = ResolverPool(threads=2, queue=1)
    t = public(Limits(0.1, 0.05, 1024), network=Network(resolver=resolver, pool=pool))
    reasons: list[str] = []
    try:
        for _ in range(6):
            with pytest.raises(OutboundFailed) as failed:
                t.fetch(f"{API}/")
            reasons.append(failed.value.reason)
        assert pool.workers <= 2
        assert reasons[:3] == ["timeout"] * 3
        assert reasons[3:] == ["saturated"] * 3
    finally:
        gate.set()
        release.set()
    deadline = time.monotonic() + 2
    while pool.running and time.monotonic() < deadline:
        threading.Event().wait(0.01)
    with pytest.raises(OutboundRefused) as again:  # 풀이 돌아왔다 — 이제 주소 판정까지 간다
        public(Limits(1, 1, 1024), network=Network(resolver=resolver, pool=pool)).fetch(f"{API}/")
    assert again.value.reason == "private_address"
    assert pool.workers <= 2


def test_request_and_prepared_repr_hide_header_values_and_body() -> None:
    """`Request`·`_Prepared` 의 repr(로그·예외 문맥)에 비밀 머리 값·폼 본문이 나가지 않는다."""
    from sandcorp_kit.core.outbound.transport import _Prepared
    from sandcorp_kit.core.outbound.wire import Request

    headers = (("x-api-key", "k-secret-1"), ("Authorization", "Bearer t-secret-2"))
    body = b"client_secret=c-secret-3"
    request = Request(
        ip="203.0.113.7",
        scheme="https",
        host="api.vendor.test",
        port=443,
        method="POST",
        target="/token",
        headers=headers,
        body=body,
        connect_timeout=1.0,
        deadline=2.0,
        max_bytes=10,
    )
    prepared = _Prepared(parse("https://api.vendor.test/token"), True, headers, body, ())
    for text in (repr(request), repr(prepared), str(request)):
        assert "secret" not in text
        assert "x-api-key" in text and "Authorization" in text and "24 bytes" in text


def test_default_network_does_not_leave_the_test_process() -> None:
    """시험(conftest)에서 전송기를 네트워크 없이 만들면 바깥으로 나가지 않는다 — 해석부터 거부."""
    with pytest.raises(OSError, match="시험은 바깥에 나가지 않는다"):
        public().network.resolver("example.com", 443)
