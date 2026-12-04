"""`tools/check_test_time.py` — 시험의 고정 대기·현재 시각 직접 읽기 금지."""

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[2]


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "check_test_time", ROOT / "tools" / "check_test_time.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclass 가 모듈을 찾는다
    spec.loader.exec_module(module)
    return module


check = _load()


def _python(code: str) -> list[str]:
    return [v.rule for v in check.check_python("t.py", code)]


def _typescript(code: str) -> list[str]:
    return [v.rule for v in check.check_typescript("t.spec.ts", code)]


@pytest.mark.parametrize(
    ("code", "rules"),
    [
        ("import time\ntime.sleep(1)", ["W001"]),
        ("from time import sleep as nap\nnap(0.1)", ["W001"]),
        ("import asyncio\nasyncio.sleep(0)", []),
        ("from datetime import UTC, datetime\ndatetime.now(UTC)", ["K001"]),
        ("import datetime as dt\ndt.date.today()", ["K001"]),
        ("from django.utils import timezone\ntimezone.now()", ["K001"]),
        ("import time\ntime.time()", ["K001"]),
        ("import time\ntime.monotonic()", []),
        ("clock.sleep(1)\nclock.now()", []),
        ("import time\ntime.sleep(1)  # wait-allow — 까닭", []),
        ("import time\n# clock-allow — 까닭\ntime.time()", []),
        ("import time\ntime.sleep(1)  # wait-allow", ["W001"]),
        ("import time\ntime.sleep(1)  # clock-allow — 다른 규칙의 예외", ["W001"]),
    ],
)
def test_python_rules(code: str, rules: list[str]) -> None:
    assert _python(code) == rules


@pytest.mark.parametrize(
    ("code", "rules"),
    [
        ("await page.waitForTimeout(100);", ["W001"]),
        ("await expect.poll(() => x).toBe(1);", ["W001"]),
        ("setTimeout(done, 10);", ["W001"]),
        ("test.setTimeout(3000);", []),
        ("const t = Date.now();", ["K001"]),
        ("const d = new Date();", ["K001"]),
        ('const d = new Date("2026-01-01");', []),
        ("// waitForTimeout 은 쓰지 않는다", []),
        ("// wait-allow — 까닭\nsetTimeout(done, 10);", []),
    ],
)
def test_typescript_rules(code: str, rules: list[str]) -> None:
    assert _typescript(code) == rules


def test_repository_tests_do_not_depend_on_time() -> None:
    assert [str(v) for v in check.check_repository(ROOT)] == []
