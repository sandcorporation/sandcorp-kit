"""문서 렌더러 앞의 apt 설치 기다림(conftest `_await_documents_runtime`, #192).

설치(HarfBuzz 부분집합)는 시험 앞이 아니라 렌더러 자식을 처음 띄우는 자리에서 기다린다 —
그 사이 다른 시험이 먼저 돈다. 설치가 실패했으면 그 자리가 실패한다.
"""

import importlib.util
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from sandcorp_kit.documents import render

ROOT = Path(__file__).resolve().parents[1]


def _gate() -> ModuleType:
    """conftest 를 따로 한 벌 불러 와 기다림의 상태(`_apt_outcome`)를 이 시험 몫으로 쓴다."""
    spec = importlib.util.spec_from_file_location("conftest_gate_copy", ROOT / "conftest.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        del sys.modules[spec.name]
    return module


def test_without_a_status_file_nothing_waits(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("KIT_TEST_APT_STATUS", raising=False)
    gate = _gate()

    started = time.monotonic()
    gate._await_documents_runtime()

    assert time.monotonic() - started < 0.5 and gate._apt_outcome is None


def test_waits_until_the_install_finishes_then_remembers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    status = tmp_path / "apt.status"
    monkeypatch.setenv("KIT_TEST_APT_STATUS", str(status))
    gate = _gate()
    written: list[float] = []

    def finish_install() -> None:
        # 적고 나서 쓴다 — 기다림은 쓰자마자 돌아올 수 있다.
        written.append(time.monotonic())
        status.write_text("0\n")

    timer = threading.Timer(0.15, finish_install)
    timer.start()

    gate._await_documents_runtime()
    returned = time.monotonic()
    timer.join()
    status.unlink()  # 기억했으면 다시 기다리지 않는다
    gate._await_documents_runtime()

    assert written and returned >= written[0]  # 설치가 끝난 뒤에야 돌아온다(시간 값이 아니라 순서)
    assert gate._apt_outcome == ""


def test_failed_install_fails_the_waiting_place_with_the_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "apt.status").write_text("100\n")
    (tmp_path / "apt.log").write_text("E: 패키지를 찾을 수 없다\n")
    monkeypatch.setenv("KIT_TEST_APT_STATUS", str(tmp_path / "apt.status"))
    gate = _gate()

    for _ in range(2):  # 두 번째도 같은 사유로 실패한다
        with pytest.raises(RuntimeError, match=r"apt 설치가 실패했다\(종료 100\).*찾을 수 없다"):
            gate._await_documents_runtime()


def test_install_that_never_ends_fails_after_the_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("KIT_TEST_APT_STATUS", str(tmp_path / "apt.status"))
    gate = _gate()
    gate.__dict__["_APT_WAIT_SECONDS"] = 0.1

    with pytest.raises(RuntimeError, match="끝나지 않았다"):
        gate._await_documents_runtime()


def test_every_renderer_spawn_goes_through_the_gate() -> None:
    """자식을 띄우는 세 곳(미리 띄운 렌더러·자식 하나·`require_renderer`)은 `_env()` 를 부른다."""
    import inspect

    callers: list[Callable[..., Any]] = [
        render._Forkserver.__init__,
        render._start,
        render.require_renderer,
    ]
    assert all("_env()" in inspect.getsource(fn) for fn in callers)
    assert render._env.__name__ == "gated_env"


def test_a_document_test_waits_for_the_install_before_its_own_clock_starts() -> None:
    """무작위 순서로 문서 시험이 일찍 와도 apt 기다림이 시험 하나의 10초(pytest-timeout)를 먹지
    않는다 — 기다림은 시험 프로토콜 맨 앞(타이머보다 바깥)에서 한다(#192)."""
    kit = _gate()
    hook = kit.pytest_runtest_protocol

    marks = getattr(hook, "pytest_impl", {})
    assert marks.get("tryfirst") is True and marks.get("wrapper") is True
