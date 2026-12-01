"""`spec/vectors/core/compat/outbound/jwks.json` 실행기 — 자원 서버 JWKS 받기 호환 벡터."""

import json
from datetime import UTC, datetime

import pytest
from django.test import override_settings

from sandcorp_kit.auth.jwks import clear_jwks_caches
from sandcorp_kit.auth.outbound import Outbound, Reply, use_transport
from sandcorp_kit.auth.testing import FakeIssuer
from sandcorp_kit.auth.tokens import TokenRejected, validate_access_token
from sandcorp_kit.core.clock import FixedClock, use_clock
from tests.vectors import Case, cases, load

VECTOR = load("core/compat/outbound/jwks.json")
FIXTURES = VECTOR["fixtures"]
KEYS = {"jwks_uri", "replies", "dns", "allow", "prime", "was"}


def _reply(issuer: FakeIssuer, spec: dict[str, object]) -> Reply:
    if spec.get("fail"):
        raise OSError("연결 실패")
    if spec.get("keys"):
        body = json.dumps(issuer.jwks()).encode()
    elif "size" in spec:
        body = b"x" * int(str(spec["size"]))
    elif "text" in spec:
        body = str(spec["text"]).encode()
    else:
        body = json.dumps(spec.get("json")).encode()
    return Reply(int(str(spec.get("status", 200))), body)


@pytest.mark.parametrize("case", cases(VECTOR, KEYS))
def test_jwks_compat(case: Case) -> None:
    jwks_uri = case.get("jwks_uri", FIXTURES["jwks_uri"])
    issuer = FakeIssuer(FIXTURES["iss"], jwks_uri, audience=FIXTURES["audience"])
    trusted = {"iss": issuer.iss, "jwks_uri": jwks_uri, "audience": issuer.audience}
    settings = {
        "AUTH": {"MODES": ["resource_server"], "TRUSTED_ISSUERS": [trusted]},
        "OUTBOUND": {"ALLOW": case.get("allow", [])},
    }
    clock = FixedClock(datetime(2026, 3, 1, 9, 0, tzinfo=UTC))
    replies: dict[str, dict[str, object]] = {}

    def transport(call: Outbound) -> Reply:
        if call.url in replies:
            return _reply(issuer, replies[call.url])
        return issuer(call)

    clear_jwks_caches()
    with override_settings(SANDCORP_KIT=settings), use_transport(transport), use_clock(clock):
        if case.get("prime"):
            validate_access_token(issuer.token("warmup"))
            clock.advance(601)
        replies.update(case.get("replies", {}))
        expect = case["expect"]
        try:
            validate_access_token(issuer.token("kim", lifetime=3600))
        except TokenRejected as error:
            assert (False, error.reason) == (expect["accepted"], expect["reason"])
        else:
            assert expect["accepted"], f"받으면 안 된다: {expect['reason']}"
    clear_jwks_caches()
