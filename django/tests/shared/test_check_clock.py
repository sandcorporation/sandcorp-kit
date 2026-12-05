"""`tools/check_clock.py`·ruff TID251 — 시각·난수 직접 사용 금지의 모든 입구(#65)."""

import ast
import importlib.util
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[3]
DJANGO = ROOT / "django"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_clock", ROOT / "tools/check_clock.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclass 가 모듈을 찾는다
    spec.loader.exec_module(module)
    return module


check_clock = _load()


def _rules(tmp_path: Path, code: str) -> list[str]:
    (tmp_path / "code.py").write_text(code)
    return [v.rule for v in check_clock.check_paths([tmp_path])]


@pytest.mark.parametrize(
    ("code", "rule"),
    [
        ("timezone.localtime()", "C001"),
        ("timezone.localdate()", "C001"),
        ("localtime()", "C001"),
        ("time.gmtime()", "C001"),
        ("time.localtime()", "C001"),
        ("time.ctime()", "C001"),
        ("importlib.import_module('secrets')", "C002"),
        ("import_module('random')", "C002"),
        ("__import__('secrets')", "C002"),
        ("import_module('urllib.request')", "C002"),
        ("import_module('http.client')", "C002"),
        ("__import__('socket')", "C002"),
        ("import_module('requests.adapters')", "C002"),
        ("getattr(timezone, 'now')()", "C003"),
        ("getattr(uuid, 'uuid4')()", "C003"),
        ("getattr(crypto, 'get_random_string')(8)", "C003"),
    ],
)
def test_forbidden_path_is_reported(tmp_path: Path, code: str, rule: str) -> None:
    assert _rules(tmp_path, code) == [rule]


@pytest.mark.parametrize(
    "code",
    [
        "timezone.localtime(now())",
        "timezone.localdate(value)",
        "time.gmtime(0)",
        "import_module('sandcorp_kit.core.ids')",
        "getattr(row, 'name')",
        "timezone.localtime()  # check_clock: allow — 시험",
    ],
)
def test_allowed_path_is_not_reported(tmp_path: Path, code: str) -> None:
    assert _rules(tmp_path, code) == []


def test_clock_and_ids_modules_are_allowed(tmp_path: Path) -> None:
    (tmp_path / "core").mkdir()
    (tmp_path / "core/clock.py").write_text("time.localtime()")
    assert check_clock.check_paths([tmp_path]) == []


def test_kit_code_has_no_violations(
    kit_and_demo_parsed: dict[Path, tuple[str, ast.Module]],
) -> None:
    kit = DJANGO / "src/sandcorp_kit"
    assert (
        check_clock.check_parsed({p: v for p, v in kit_and_demo_parsed.items() if kit in p.parents})
        == []
    )


@pytest.mark.parametrize(
    "code",
    [
        "from django.utils.crypto import get_random_string",
        "import time\ntime.gmtime(0)",
        "import time\ntime.localtime(0)",
        "import time\ntime.ctime()",
        "import urllib.request",
        "from http.client import HTTPSConnection",
        "import httpx",
        "import socket\nsocket.create_connection(('a', 1))",
        "import socket\nsocket.getaddrinfo('a', 1)",
        "import socket\nsocket.socket()",
    ],
)
def test_ruff_bans_name_in_kit_code(code: str) -> None:
    """ruff TID251 — 키트 코드(`src/sandcorp_kit/`) 자리로 읽힌 코드에서 금지 이름을 잡는다."""
    ruff = Path(sys.executable).parent / "ruff"
    done = subprocess.run(
        [
            str(ruff),
            "check",
            "--select",
            "TID251",
            "--stdin-filename",
            "src/sandcorp_kit/core/sample.py",
            "-",
        ],
        input=code,
        capture_output=True,
        text=True,
        cwd=DJANGO,
        check=False,
    )
    assert "TID251" in done.stdout, done.stdout + done.stderr


def test_ruff_bans_name_in_migrations() -> None:
    ruff = Path(sys.executable).parent / "ruff"
    done = subprocess.run(
        [
            str(ruff),
            "check",
            "--select",
            "TID251",
            "--stdin-filename",
            "src/sandcorp_kit/core/migrations/0009_x.py",
            "-",
        ],
        input="import uuid\nuuid.uuid4()\n",
        capture_output=True,
        text=True,
        cwd=DJANGO,
        check=False,
    )
    assert "TID251" in done.stdout, done.stdout + done.stderr
