"""`tools/junit_report.py` — junit 에서 칸별 시험 수와 느린 시험을 읽는다(#150)."""

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

ROOT = Path(__file__).resolve().parents[2]

JUNIT = """<?xml version="1.0" encoding="utf-8"?>
<testsuites><testsuite name="pytest" tests="3">
  <testcase classname="tests.test_a" name="test_fast" time="0.010">
    <properties><property name="cpu_seconds" value="0.004"/></properties></testcase>
  <testcase classname="tests.test_a" name="test_slow" time="2.500">
    <properties><property name="cpu_seconds" value="0.900"/></properties></testcase>
  <testcase classname="tests.test_b" name="test_skip" time="0.000"><skipped message="x"/></testcase>
  <testcase classname="tests.test_b" name="test_bad" time="0.100"><failure message="x"/></testcase>
</testsuite></testsuites>
"""


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "junit_report", ROOT / "tools" / "junit_report.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclass 가 모듈을 찾는다
    spec.loader.exec_module(module)
    return module


report = _load()


def test_counts_and_watched_values(tmp_path: Path) -> None:
    path = tmp_path / "junit.xml"
    path.write_text(JUNIT, encoding="utf-8")

    cases = report.read(str(path))
    text = report.render(cases, 1, ["test_slow", "test_missing"])

    assert report.counts(cases) == {"수집": 4, "통과": 2, "건너뜀": 1, "실패": 1}
    assert "수집 4 · 통과 2 · 건너뜀 1 · 실패 1" in text
    assert "본문 CPU 0.900초 · 벽시계 2.500초 · passed" in text
    assert "지켜볼 시험 test_missing: 없음" in text
