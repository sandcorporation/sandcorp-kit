"""CI 행렬의 각 칸이 의도한 Python·Django·DB 에서 실제로 도는지 확인한다.

기대값은 CI 가 환경변수로 준다. 로컬(CI 환경변수 없음)에서는 건너뛰고,
CI 에서 기대값이 빠지면 조용히 넘어가지 않고 실패한다.
"""

import os
import platform

import django
import pytest
from django.db import connection


def _expected(name: str) -> str:
    value = os.environ.get(name)
    if value is None:
        if os.environ.get("CI"):
            pytest.fail(f"CI 에 {name} 가 없다")
        pytest.skip(f"{name} 없음")
    return value


def _same_series(actual: str, expected: str) -> bool:
    return actual == expected or actual.startswith(f"{expected}.")


# 행렬 칸(DB 칸)마다 도는 확인이라 DB 칸에서 돈다(`--kit-scope db`) — DB 없는 잡은 EXPECT_* 가 없다.
@pytest.mark.kit_db_connection
def test_python_matches_matrix() -> None:
    assert _same_series(platform.python_version(), _expected("EXPECT_PYTHON"))


@pytest.mark.kit_db_connection
def test_django_matches_matrix() -> None:
    assert _same_series(django.get_version(), _expected("EXPECT_DJANGO"))


@pytest.mark.django_db
def test_database_matches_matrix() -> None:
    vendor, version = _expected("EXPECT_DB").split(":")

    connection.ensure_connection()
    actual = ".".join(str(part) for part in connection.get_database_version())

    assert connection.vendor == vendor
    assert _same_series(actual, version)
