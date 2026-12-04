"""`spec/vectors/core/compat/outbound/cimd.json` 실행기 — CIMD 받기의 가장자리 호환 벡터.

입력 모양·실행기는 `test_vectors_auth_cimd.py` 와 같다(fixtures 도 `auth/cimd-fetch.json`).
"""

import pytest

from tests.auth.test_vectors_auth_cimd import KEYS, run_case
from tests.vectors import Case, cases, load

VECTOR = load("core/compat/outbound/cimd.json")


@pytest.mark.parametrize("case", cases(VECTOR, KEYS | {"was"}))
def test_cimd_compat(case: Case) -> None:
    run_case(case)
