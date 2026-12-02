"""`spec/vectors/auth/resource-token.json` 실행기 — 자원 서버 액세스 토큰 검증."""

import base64
import json
from collections.abc import Mapping
from datetime import UTC, datetime

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from django.test import override_settings

from sandcorp_kit.auth.jwks import clear_jwks_caches
from sandcorp_kit.auth.outbound import use_network
from sandcorp_kit.auth.testing import FakeIssuer
from sandcorp_kit.auth.tokens import TokenRejected, validate_access_token
from sandcorp_kit.core.clock import FixedClock, use_clock
from tests.vectors import Case, cases, load

VECTOR = load("auth/resource-token.json")
FIXTURES = VECTOR["fixtures"]
KEYS = {"claims", "audience", "advance", "typ", "sign", "rotate_after_warmup"}
KEYS |= {"jwks_down_after_warmup", "scope_map", "issuer_config"}


def _b64(data: Mapping[str, object]) -> str:
    return base64.urlsafe_b64encode(json.dumps(data).encode()).rstrip(b"=").decode()


def _mint(issuer: FakeIssuer, case: Case) -> str:
    spec = FIXTURES["token"]
    claims = {"scope": spec["scope"], "client_id": spec["client_id"], "tenant": spec["tenant"]}
    claims |= case.get("claims", {})
    token = issuer.token(
        spec["sub"],
        lifetime=spec["lifetime"],
        typ=case.get("typ", "at+jwt"),
        **claims,
    )
    sign = case.get("sign")
    if sign is None:
        return token
    claims = jwt.decode(token, options={"verify_signature": False})
    header = {"kid": issuer.kid, "typ": "at+jwt"}
    if sign == "hs256":
        return jwt.encode(claims, "x" * 32, algorithm="HS256", headers=header)
    if sign == "none":
        return f"{_b64(header | {'alg': 'none'})}.{_b64(claims)}."
    if sign == "other_key":
        other = Ed25519PrivateKey.generate()
        return jwt.encode(claims, other, algorithm="EdDSA", headers=header | {"kid": "other"})
    if sign == "tamper_payload":
        head, _, signature = token.split(".")
        return ".".join([head, _b64(claims | {"scope": "booking.*"}), signature])
    assert sign == "garbage"
    return "not-a-jwt"


@pytest.mark.parametrize("case", cases(VECTOR, KEYS))
def test_resource_token(case: Case) -> None:
    fixture = FIXTURES["issuer"]
    issuer = FakeIssuer(
        fixture["iss"],
        fixture["jwks_uri"],
        audience=fixture["audience"],
        tenant_claim=fixture["tenant_claim"],
    )
    clear_jwks_caches()
    configured = fixture | case.get("issuer_config", {})
    configured |= {"scope_map": case["scope_map"]} if "scope_map" in case else {}
    settings = {"AUTH": {"MODES": ["resource_server"], "TRUSTED_ISSUERS": [configured]}}
    clock = FixedClock(datetime(2026, 3, 1, 9, 0, tzinfo=UTC))
    with override_settings(SANDCORP_KIT=settings), use_network(issuer.network), use_clock(clock):
        allowed = configured.get("typ", "at+jwt")
        warmup_typ = allowed if isinstance(allowed, str) else allowed[0]
        validate_access_token(issuer.token("warmup", typ=warmup_typ or None))
        if case.get("rotate_after_warmup"):
            issuer.rotate()
        if case.get("jwks_down_after_warmup"):
            issuer.serving = False
            clock.advance(601)
        token = _mint(issuer, case)
        clock.advance(case.get("advance", 0))
        expect = case["expect"]
        try:
            access = validate_access_token(token, audience=case.get("audience"))
        except TokenRejected as error:
            assert (False, error.reason) == (expect["accepted"], expect["reason"])
        else:
            assert expect["accepted"], f"받으면 안 된다: {expect['reason']}"
            assert access.scopes == set(expect.get("scopes", ["booking.read"]))
            assert access.raw_scopes == set(expect.get("raw_scopes", ["booking.read"]))
    clear_jwks_caches()
