"""등록부 규칙(X03)의 실제 입구 — 앱 적재 때 겹침·틀린 선언이면 관리 명령 종료 1·점검·WSGI 기동
거부. 서브프로세스로 `example/manage.py`·`config.wsgi` 를 띄운다. 시험 도구(`isolated`·`unsealed`·
`for_this_test`)는 `TESTING` 밖에서 `TestingOnly`.
"""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Callable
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


def _start(entrance: str, fault: str | None) -> subprocess.Popen[str]:
    env = {
        **os.environ,
        "PYTHONPATH": os.pathsep.join([str(DJANGO), str(DJANGO / "example")]),
        "DJANGO_SETTINGS_MODULE": "tests.registry_fault_settings",
        "KIT_ALLOW_FAKE": "1",
        "KIT_REGISTRY_FAULT": "" if fault is None else FAULTS[fault][0],
    }
    return subprocess.Popen(
        [sys.executable, *ENTRANCES[entrance]],
        cwd=DJANGO,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


CASES: list[tuple[str, str | None]] = [
    (entrance, fault) for entrance in sorted(ENTRANCES) for fault in sorted(FAULTS)
]
CASES += [(entrance, None) for entrance in ("check", "wsgi")]


Started = dict[tuple[str, str | None], subprocess.Popen[str]]


def _start_all() -> Started:
    """입구 서브프로세스(시작에 각각 0.5초 안팎의 CPU)를 한 번에 띄운다 — 독립된 프로세스들이라
    시험 본문·판정은 그대로고 벽시계만 준다."""
    return {case: _start(*case) for case in CASES}


def _finish(process: subprocess.Popen[str]) -> subprocess.CompletedProcess[str]:
    out, err = process.communicate(timeout=60)
    return subprocess.CompletedProcess(process.args, process.returncode, out, err)


_early: Started | None = None
_results: dict[tuple[str, str | None], subprocess.CompletedProcess[str]] | None = None


def kit_prestart() -> None:
    """수집이 끝나면 conftest 가 부른다 — 서브프로세스는 DB 와 무관해 다른 시험이 도는 동안 먼저
    돌려 둔다. 회수(wait)는 `ran` 픽스처까지 미룬다: 시험 본문 중에 회수하면 자식이 쓴 CPU 가
    `RUSAGE_CHILDREN` 으로 그 시험의 CPU 한도에 얹힌다."""
    global _early
    _early = _start_all()


@pytest.fixture(scope="module")
def ran() -> dict[tuple[str, str | None], subprocess.CompletedProcess[str]]:
    # 모듈 픽스처는 실행 순서에 따라 다시 만들어질 수 있다 — 결과는 한 번만 받는다.
    global _results
    if _results is None:
        started = _early if _early is not None else _start_all()
        _results = {case: _finish(process) for case, process in started.items()}
    return _results


def test_prestart_leaves_the_children_unreaped(monkeypatch: pytest.MonkeyPatch) -> None:
    started: list[object] = []

    class Unreaped:
        def __getattr__(self, name: str) -> None:
            raise AssertionError(f"미리 띄우는 자리에서 회수했다: {name}")

    def start(entrance: str, fault: str | None) -> Unreaped:
        started.append((entrance, fault))
        return Unreaped()

    monkeypatch.setattr(sys.modules[__name__], "_start", start)
    monkeypatch.setattr(sys.modules[__name__], "_early", None)

    kit_prestart()

    assert started == CASES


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
