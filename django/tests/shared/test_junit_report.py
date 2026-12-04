"""`tools/junit_report.py` — junit 에서 칸별 시험 수와 느린 시험을 읽는다(#150)."""

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

ROOT = Path(__file__).resolve().parents[3]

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


PHASED = """<?xml version="1.0" encoding="utf-8"?>
<testsuites><testsuite name="pytest" tests="3">
  <testcase classname="tests.test_a" name="test_one" time="1.000">
    <properties><property name="cpu_seconds" value="0.400"/>
    <property name="setup_seconds" value="0.500"/><property name="call_seconds" value="0.400"/>
    </properties></testcase>
  <testcase classname="tests.test_a" name="test_two" time="0.600">
    <properties><property name="cpu_seconds" value="0.100"/>
    <property name="setup_seconds" value="0.300"/><property name="call_seconds" value="0.200"/>
    </properties></testcase>
  <testcase classname="tests.test_b" name="test_three" time="0.200">
    <properties><property name="cpu_seconds" value="0.100"/>
    <property name="setup_seconds" value="0.050"/><property name="call_seconds" value="0.100"/>
    </properties></testcase>
</testsuite></testsuites>
"""


def test_phases_modules_and_normalized_value(tmp_path: Path) -> None:
    path = tmp_path / "junit.xml"
    path.write_text(PHASED, encoding="utf-8")

    cases = report.read(str(path))
    setup, call, teardown = report.phases(cases)
    text = report.render(cases, 5, [], step_seconds=3.6)

    assert (round(setup, 3), round(call, 3), round(teardown, 3)) == (0.85, 0.7, 0.25)
    assert "단계 합 — setup 0.8초 · call 0.7초 · teardown 0.2초" in text
    assert "정규화 — 시험 벽시계 합 ÷ 본문 CPU 3.00 · pytest 단계 4초 ÷ 본문 CPU 6.00" in text
    # 모듈은 벽시계 합이 큰 순: test_a(1.6초) 다음 test_b(0.2초).
    modules = report.by_module(cases)
    assert [(m[0], m[1]) for m in modules] == [("tests.test_a", 2), ("tests.test_b", 1)]
    assert text.index("tests.test_a") < text.index("tests.test_b")


def test_report_sums_time_per_test_folder() -> None:
    def case(classname: str, wall: float) -> object:
        return report.Case(f"{classname}::test_x", wall, None, "passed")

    cases = [
        case("tests.commerce.test_commerce_cart", 1.5),
        case("tests.commerce.test_commerce_stock", 0.5),
        case("tests.shared.test_ci_gate", 0.25),
        case("example.tests.test_mcp_demo", 3.0),
        case("tests.test_a", 0.1),
    ]

    assert report.by_folder(cases) == [
        ("example/tests", 1, 3.0),
        ("tests/commerce", 2, 2.0),
        ("tests/shared", 1, 0.25),
        ("tests", 1, 0.1),
    ]
    assert "  2.00초  시험    2  tests/commerce" in report.render(cases, 1, [])


def test_old_junit_without_phase_properties_still_renders(tmp_path: Path) -> None:
    path = tmp_path / "junit.xml"
    path.write_text(JUNIT, encoding="utf-8")

    cases = report.read(str(path))

    assert report.phases(cases) is None
    assert "단계 합" not in report.render(cases, 1, [])


def test_deadline_warning_appears_only_in_the_last_fifth_of_the_margin() -> None:
    started = 1_000_000.0
    deadline = started + 160
    assert report.deadline_warning(deadline, started + 100) is None
    assert report.deadline_warning(deadline, started + 128) is None  # 128초 — 경계는 아직 괜찮다
    late = report.deadline_warning(deadline, started + 129)
    assert late is not None and late.startswith("::warning::")
    assert "129초" in late and "128초" in late
    assert report.deadline_warning(deadline, started + 159) is not None


def test_main_prints_the_warning_after_the_report(tmp_path: Path, capsys: object) -> None:
    import time

    path = tmp_path / "junit.xml"
    path.write_text(JUNIT, encoding="utf-8")
    # clock-allow — 하위 프로세스가 실제 시각으로 마감을 견준다
    late = time.time() - 150 + 160  # 시작이 150초 전
    assert report.main([str(path), "--deadline", str(late)]) == 0
    out = capsys.readouterr().out  # type: ignore[attr-defined]
    assert out.rstrip().splitlines()[-1].startswith("::warning::")
    # clock-allow — 하위 프로세스가 실제 시각으로 마감을 견준다
    fresh = time.time() - 10 + 160
    assert report.main([str(path), "--deadline", str(fresh)]) == 0
    assert "::warning::" not in capsys.readouterr().out  # type: ignore[attr-defined]
