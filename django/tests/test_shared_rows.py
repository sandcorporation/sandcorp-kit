"""모듈 범위 공유 준비 틀(`tests/shared.py`, #192) — 사례 파일을 하위 pytest 로 돌려 결과를 본다.

공유 행이 시험마다 깊은 복사로 가고, 세이브포인트 롤백으로 시험끼리 안 새고, transactional
시험은 공유를 안 쓰고, 롤백되지 않는 쓰기는 지문 검사가 그 시험을 실패시킨다.
"""

from __future__ import annotations

import os
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
from django.db import connection

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def outcomes(tmp_path_factory: pytest.TempPathFactory) -> dict[str, str]:
    junit = tmp_path_factory.mktemp("shared") / "junit.xml"
    env = dict(os.environ)
    # 이 시험의 DB 와 겹치지 않게 하위 pytest 는 시험 DB 이름을 따로 쓴다.
    env["DB_NAME"] = f"{env.get('DB_NAME', 'shared_cases')}_shared_cases"
    command = [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-q", "--timeout=60"]
    command += [f"--junitxml={junit}", "tests/shared_cases/cases_shared_rows.py"]
    done = subprocess.run(
        command,
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    found: dict[str, str] = {}
    for node in ET.parse(junit).getroot().iter("testcase"):
        name = str(node.get("name"))
        # 시험 본문이 통과해도 teardown 의 지문 검사가 실패시키면 error/failure 요소가 붙는다.
        kinds = [child.tag for child in node if child.tag in ("failure", "error", "skipped")]
        found[name] = "+".join(kinds) or "passed"
    found["__stdout__"] = done.stdout
    return found


@pytest.mark.skipif(connection.vendor == "sqlite", reason="공유 틀은 PostgreSQL·MySQL 에서만")
def test_well_behaved_tests_share_rows_without_leaking(outcomes: dict[str, str]) -> None:
    for name in (
        "test_one_sees_the_shared_row_and_changes_only_its_copy",
        "test_two_gets_a_fresh_copy_and_not_the_other_tests_rows",
        "test_three_sees_the_rows_back_as_built",
        "test_four_without_shared_rows_sees_none",
        "test_five_transactional_builds_its_own",
        "test_seven_cleans_up_the_leak_without_shared_rows",
        "test_eight_reopens_the_shared_rows_from_scratch_after_the_failure",
    ):
        assert outcomes[name] == "passed", (name, outcomes["__stdout__"][-1500:])


@pytest.mark.skipif(connection.vendor == "sqlite", reason="공유 틀은 PostgreSQL·MySQL 에서만")
def test_a_committed_write_to_a_shared_table_fails_that_test(outcomes: dict[str, str]) -> None:
    # 본문은 통과하고 끝의 지문 검사가 그 시험을 실패(error 로 보고)시킨다.
    assert outcomes["test_six_leaks_a_committed_write_and_is_caught"] == "error"
    assert "공유 표 kit_core_tenant" in outcomes["__stdout__"]
