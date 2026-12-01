"""`spec/vectors/core/compat/outbound/social.json` 실행기 — 소셜 로그인 바깥 호출 호환 벡터."""

import ipaddress
import json
from datetime import UTC, datetime
from typing import cast

import pytest
from django.contrib.auth.models import User
from django.test import Client

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.auth.jwks import clear_jwks_caches
from sandcorp_kit.auth.models import ExternalIdentity
from sandcorp_kit.auth.outbound import use_network
from sandcorp_kit.auth.testing import FakeProviders
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.outbound.errors import Stage
from sandcorp_kit.core.outbound.testing import FakeNetwork
from tests.social import RECORDED, clients, social_login
from tests.vectors import Case, cases, load

pytestmark = pytest.mark.django_db

VECTOR = load("core/compat/outbound/social.json")
SUBS = VECTOR["fixtures"]["subs"]
KEYS = {"provider", "replies", "dns", "was"}


def install(net: FakeNetwork, url: str, spec: dict[str, object]) -> None:
    """`replies` 한 칸을 FakeNetwork 고정본으로(jwks.json 실행기도 쓴다)."""
    if "size" in spec:
        body = b"x" * int(str(spec["size"]))
    elif "text" in spec:
        body = str(spec["text"]).encode()
    else:
        body = json.dumps(spec.get("json")).encode()
    if "pad_to" in spec:  # JSON 뒤 공백 — 한도 경계(Limits.API 1MB)
        body = body.ljust(int(str(spec["pad_to"])))
    net.reply(
        url,
        status=int(str(spec.get("status", 200))),
        headers=cast(dict[str, str], spec.get("headers", {})),
        body=body,
        fail=cast(Stage | None, spec.get("fail")),
    )


def private_hosts_untouched(net: FakeNetwork, dns: dict[str, list[str]]) -> bool:
    """사설 주소로 풀린 이름에는 요청 바이트가 하나도 가지 않았다."""
    private = {
        host
        for host, addresses in dns.items()
        if not all(ipaddress.ip_address(a).is_global for a in addresses)
    }
    return not [call for call in net.calls if call.host in private]


@pytest.mark.parametrize("case", cases(VECTOR, KEYS))
def test_social_compat(case: Case) -> None:
    provider = case["provider"]
    user = User.objects.create_user("kim")
    ExternalIdentity.objects.create(
        user=user, provider=provider, provider_sub=SUBS[provider], linked_at=datetime.now(UTC)
    )
    dns = case.get("dns", {})
    net = FakeNetwork(dns)
    fakes = FakeProviders(RECORDED, clients(), net=net)
    for url, spec in case.get("replies", {}).items():
        install(net, url, spec)
    clear_jwks_caches()
    with use_clock(FixedClock(datetime(2026, 3, 1, 9, 0, tzinfo=UTC))), use_network(net.network):
        response = social_login(Client(), fakes, provider, SUBS[provider])
    clear_jwks_caches()
    assert private_hosts_untouched(net, dns)
    expect = case["expect"]
    body = response.json()
    if expect["status"] == 200:
        assert (response.status_code, body["status"]) == (200, expect["result"])
        return
    assert (response.status_code, body["error"]) == (expect["status"], expect["error"])
    reasons = AuditEvent.objects.filter(kind="security", action="auth.login.failed")
    assert list(reasons.values_list("meta__reason", flat=True)) == [f"social_{expect['reason']}"]
