"""`spec/vectors/auth/totp.json` 실행기."""

import base64
from datetime import UTC, datetime

import pytest

from sandcorp_kit.auth.totp import code_at, match_step, step_of
from tests.vectors import Case, cases, load

VECTOR = load("auth/totp.json")


def test_fixture_secrets_agree() -> None:
    fixtures = VECTOR["fixtures"]
    encoded = base64.b32encode(fixtures["secret_ascii"].encode()).decode()
    assert encoded == fixtures["secret_base32"]


@pytest.mark.parametrize("case", cases(VECTOR, {"op", "unix", "code", "last_step"}))
def test_totp_vector(case: Case) -> None:
    secret = VECTOR["fixtures"]["secret_base32"]
    at = datetime.fromtimestamp(case["unix"], tz=UTC)
    if case["op"] == "code":
        assert {"code": code_at(secret, step_of(at))} == case["expect"]
    elif case["op"] == "match":
        got = match_step(secret, case["code"], at, case["last_step"])
        assert {"step": got} == case["expect"]
    else:
        pytest.fail(f"모르는 op: {case['op']}")
