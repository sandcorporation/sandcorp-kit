"""`spec/vectors/privacy/encrypted-field.json` 실행기 — 고정 키·nonce 의 봉인·열기·블라인드."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

import pytest
from django.conf import settings
from django.test import override_settings

from sandcorp_kit.core import crypto
from tests.vectors import Case, cases, load

VECTOR = load("privacy/encrypted-field.json")
FIXTURES = VECTOR["fixtures"]
NONCE = bytes.fromhex(FIXTURES["nonce_hex"])


@contextmanager
def fixed_keys() -> Iterator[None]:
    conf = {"KEYS": FIXTURES["operating"], "RECOVERY_KEYS": "", "INDEX_KEY": FIXTURES["index"]}
    with override_settings(SANDCORP_KIT={**settings.SANDCORP_KIT, "CRYPTO": conf}):
        yield


@pytest.mark.parametrize("case", cases(VECTOR, {"aad", "plain"}))
def test_seal_and_open(case: Case) -> None:
    with fixed_keys():
        assert crypto.seal(case["plain"], case["aad"], nonce=NONCE) == case["expect"]
        assert crypto.unseal(case["expect"], case["aad"]) == case["plain"]


@pytest.mark.parametrize("case", cases({"cases": VECTOR["reject_aad"]}, {"sealed", "aad"}))
def test_other_column_does_not_open(case: Case) -> None:
    with fixed_keys(), pytest.raises(crypto.DecryptionFailed):
        crypto.unseal(case["sealed"], case["aad"])


@pytest.mark.parametrize("case", cases({"cases": VECTOR["blind"]}, {"aad", "normalized"}))
def test_blind_index(case: Case) -> None:
    with fixed_keys():
        assert crypto.blind_digest(case["aad"], case["normalized"]) == case["expect"]
