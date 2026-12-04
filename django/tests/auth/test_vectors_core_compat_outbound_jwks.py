"""`spec/vectors/core/compat/outbound/jwks.json` 실행기 — 자원 서버 JWKS 받기 호환 벡터."""

import json
from datetime import UTC, datetime

import pytest
from django.test import override_settings

from sandcorp_kit.auth.jwks import clear_jwks_caches
from sandcorp_kit.auth.outbound import use_network
from sandcorp_kit.auth.testing import FakeIssuer
from sandcorp_kit.auth.tokens import TokenRejected, validate_access_token
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.outbound.testing import FakeNetwork
from tests.auth.test_vectors_core_compat_outbound_social import install, private_hosts_untouched
from tests.vectors import Case, cases, load

VECTOR = load("core/compat/outbound/jwks.json")
FIXTURES = VECTOR["fixtures"]
KEYS = {"iss", "jwks_uri", "replies", "dns", "allow", "prime", "was"}


@pytest.mark.parametrize("case", cases(VECTOR, KEYS))
def test_jwks_compat(case: Case) -> None:
    jwks_uri = case.get("jwks_uri", FIXTURES["jwks_uri"])
    dns = case.get("dns", {})
    net = FakeNetwork(dns)
    issuer = FakeIssuer(
        case.get("iss", FIXTURES["iss"]), jwks_uri, audience=FIXTURES["audience"], net=net
    )
    trusted = {"iss": issuer.iss, "jwks_uri": jwks_uri, "audience": issuer.audience}
    settings = {
        "AUTH": {"MODES": ["resource_server"], "TRUSTED_ISSUERS": [trusted]},
        "OUTBOUND": {"ALLOW": case.get("allow", [])},
    }
    clock = FixedClock(datetime(2026, 3, 1, 9, 0, tzinfo=UTC))
    clear_jwks_caches()
    with override_settings(SANDCORP_KIT=settings), use_network(net.network), use_clock(clock):
        if case.get("prime"):
            validate_access_token(issuer.token("warmup"))
            clock.advance(601)
        for url, spec in case.get("replies", {}).items():
            net.add_host(url.split("/")[2], ["93.184.215.14"])
            if spec.get("keys"):
                body = json.dumps(issuer.jwks()).encode()
                net.reply(url, headers=spec.get("headers", {}), body=body)
            else:
                install(net, url, spec)
        expect = case["expect"]
        try:
            validate_access_token(issuer.token("kim", lifetime=3600))
        except TokenRejected as error:
            assert (False, error.reason) == (expect["accepted"], expect["reason"])
        else:
            assert expect["accepted"], f"받으면 안 된다: {expect['reason']}"
    clear_jwks_caches()
    if not case.get("allow"):
        assert private_hosts_untouched(net, dns)
