"""`tools/check_spring_tests.py` — 시험이 하나도 안 돈 Spring 모듈(NO-SOURCE·0건)은 실패한다.

`django/tests/` 는 납품 묶음에 들지 않는다: `tools/` 를 읽는 시험은 `example/tests/` 에 두지 않는다.
"""

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[2]


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "check_spring_tests", ROOT / "tools" / "check_spring_tests.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclass 가 모듈을 찾는다
    spec.loader.exec_module(module)
    return module


check = _load()

SETTINGS = 'include(\n    "kit-core",\n    "kit-spring-boot-starter",\n    "conformance",\n)\n'


def _spring(tmp_path: Path, results: dict[str, tuple[int, int] | None]) -> Path:
    """`results`: 모듈 → (tests, skipped), None 이면 결과 폴더 없음(NO-SOURCE)."""
    (tmp_path / "settings.gradle.kts").write_text(SETTINGS, encoding="utf-8")
    for module, counts in results.items():
        if counts is None:
            continue
        folder = tmp_path / module / "build" / "test-results" / "test"
        folder.mkdir(parents=True)
        tests, skipped = counts
        (folder / "TEST-a.xml").write_text(
            f'<testsuite name="a" tests="{tests}" skipped="{skipped}" failures="0" errors="0"/>',
            encoding="utf-8",
        )
    return tmp_path


def _codes(spring: Path) -> list[str]:
    return [f"{v.module}:{v.code}" for v in check.check(spring)]


def test_all_modules_with_executed_tests_pass(tmp_path: Path) -> None:
    spring = _spring(tmp_path, {"kit-core": (5, 0), "kit-spring-boot-starter": (3, 1)})
    assert _codes(spring) == []


def test_module_without_results_no_source_is_flagged(tmp_path: Path) -> None:
    spring = _spring(tmp_path, {"kit-core": (5, 0), "kit-spring-boot-starter": None})
    assert _codes(spring) == ["kit-spring-boot-starter:S001"]


def test_module_whose_tests_were_all_skipped_or_filtered_is_flagged(tmp_path: Path) -> None:
    spring = _spring(tmp_path, {"kit-core": (0, 0), "kit-spring-boot-starter": (2, 2)})
    assert _codes(spring) == ["kit-core:S002", "kit-spring-boot-starter:S002"]


def test_exempt_module_needs_no_tests_and_exemptions_carry_a_reason(tmp_path: Path) -> None:
    spring = _spring(tmp_path, {"kit-core": (1, 0), "kit-spring-boot-starter": (1, 0)})
    assert _codes(spring) == []  # conformance 는 결과가 없어도 면제
    assert all(reason.strip() for reason in check.EXEMPT.values())


def test_unreadable_settings_is_not_a_pass(tmp_path: Path) -> None:
    (tmp_path / "settings.gradle.kts").write_text("rootProject.name = 'x'\n", encoding="utf-8")
    assert _codes(tmp_path) == ["(settings.gradle.kts):S000"]


def test_main_exit_code(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    spring = _spring(tmp_path, {"kit-core": (1, 0), "kit-spring-boot-starter": None})
    assert check.main([str(spring)]) == 1
    assert "S001" in capsys.readouterr().out


def test_every_real_spring_module_is_discovered() -> None:
    names = check.modules(ROOT / "spring")
    assert "kit-spring-boot-starter" in names
    assert set(check.EXEMPT) <= set(names)
