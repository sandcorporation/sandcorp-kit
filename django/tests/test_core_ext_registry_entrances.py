"""등록부 규칙(X03)의 실제 입구 — 앱 적재 때 겹침·틀린 선언이면 관리 명령 종료 1·점검·WSGI 기동
거부. 서브프로세스로 `example/manage.py`·`config.wsgi` 를 띄운다. 시험 도구(`isolated`·`unsealed`·
`for_this_test`)는 `TESTING` 밖에서 `TestingOnly`.
"""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import AbstractContextManager, nullcontext
from pathlib import Path

import pytest
from django.conf import settings
from django.test import override_settings

from sandcorp_kit.core.ext import TestingOnly
from sandcorp_kit.core.ext.testing import for_this_test, isolated, unsealed

DJANGO = Path(__file__).resolve().parents[1]
FAULTS = {
    "conflict": ("tests.dup_mcp_tools", "RegistryConflict"),
    "invalid": ("tests.bad_job", "JobDeclarationError"),
}
ENTRANCES = {
    "check": [str(DJANGO / "example" / "manage.py"), "check"],
    "kit_slots": [str(DJANGO / "example" / "manage.py"), "kit_slots", "list"],
    "wsgi": ["-c", "import config.wsgi"],
}


def _run(entrance: str, fault: str | None) -> subprocess.CompletedProcess[str]:
    env = {
        **os.environ,
        "PYTHONPATH": os.pathsep.join([str(DJANGO), str(DJANGO / "example")]),
        "DJANGO_SETTINGS_MODULE": "tests.registry_fault_settings",
        "KIT_ALLOW_FAKE": "1",
        "KIT_REGISTRY_FAULT": "" if fault is None else FAULTS[fault][0],
    }
    return subprocess.run(
        [sys.executable, *ENTRANCES[entrance]],
        cwd=DJANGO,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )


CASES: list[tuple[str, str | None]] = [
    (entrance, fault) for entrance in sorted(ENTRANCES) for fault in sorted(FAULTS)
]
CASES += [(entrance, None) for entrance in ("check", "wsgi")]


def _run_all() -> dict[tuple[str, str | None], subprocess.CompletedProcess[str]]:
    """입구 서브프로세스(시작에 각각 0.5초 안팎의 CPU)를 한 번에 겹쳐 돌린다 — 독립된 프로세스들이라
    시험 본문·판정은 그대로고 벽시계만 준다."""
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = {case: pool.submit(_run, *case) for case in CASES}
        return {case: future.result() for case, future in futures.items()}


_early: Future[dict[tuple[str, str | None], subprocess.CompletedProcess[str]]] | None = None


def kit_prestart() -> None:
    """수집이 끝나면 conftest 가 부른다 — 서브프로세스는 DB 와 무관해 시험 DB 를 만드는 동안(수 초)
    먼저 돌려 둔다. 첫 시험은 이미 끝난 결과를 받는다."""
    global _early
    pool = ThreadPoolExecutor(max_workers=1)
    _early = pool.submit(_run_all)
    pool.shutdown(wait=False)


@pytest.fixture(scope="module")
def ran() -> dict[tuple[str, str | None], subprocess.CompletedProcess[str]]:
    return _early.result() if _early is not None else _run_all()


@pytest.mark.parametrize("entrance", sorted(ENTRANCES))
@pytest.mark.parametrize("fault", sorted(FAULTS))
def test_app_loading_fault_stops_every_entrance(
    entrance: str, fault: str, ran: dict[tuple[str, str | None], subprocess.CompletedProcess[str]]
) -> None:
    done = ran[entrance, fault]
    assert done.returncode == 1, done.stdout + done.stderr
    assert FAULTS[fault][1] in done.stderr


@pytest.mark.parametrize("entrance", ["check", "wsgi"])
def test_entrances_start_without_fault(
    entrance: str, ran: dict[tuple[str, str | None], subprocess.CompletedProcess[str]]
) -> None:
    done = ran[entrance, None]
    assert done.returncode == 0, done.stdout + done.stderr


TOOLS: dict[str, Callable[[], AbstractContextManager[None]]] = {
    "isolated": isolated,
    "unsealed": unsealed,
    "for_this_test": lambda: _entered(nullcontext()),
}


def _entered(cm: AbstractContextManager[None]) -> AbstractContextManager[None]:
    for_this_test(cm)
    return nullcontext()


@pytest.mark.parametrize("tool", sorted(TOOLS))
def test_testing_tools_refused_outside_testing(tool: str) -> None:
    with (
        override_settings(SANDCORP_KIT={**settings.SANDCORP_KIT, "TESTING": False}),
        pytest.raises(TestingOnly),
        TOOLS[tool](),
    ):
        pass
