"""memory 백엔드 거절 점검(#168) — DEBUG 가 아니거나 다중 프로세스가 감지되면 시작 때 Error."""

from __future__ import annotations

import sys

import pytest
from django.core.checks import run_checks
from django.test import override_settings

from sandcorp_kit.core.state.checks import multi_process_hint

_ENV = ("WEB_CONCURRENCY", "UWSGI_PROCESSES", "UWSGI_WORKERS", "GUNICORN_CMD_ARGS")


@pytest.fixture(autouse=True)
def _clean_process_hints(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in _ENV:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(sys, "argv", ["pytest"])
    monkeypatch.delitem(sys.modules, "uwsgi", raising=False)


def _ids() -> set[str]:
    return {m.id for m in run_checks() if m.id in {"kit_core.E203", "kit_core.E204"}}


@override_settings(DEBUG=False, KIT_STATE_BACKEND="memory")
def test_memory_outside_debug_is_rejected() -> None:
    assert _ids() == {"kit_core.E203"}


@override_settings(DEBUG=True, KIT_STATE_BACKEND="memory")
def test_memory_in_debug_with_one_process_is_accepted() -> None:
    assert _ids() == set()


@override_settings(DEBUG=False, KIT_STATE_BACKENDS={"cache": "memory"})
def test_one_port_on_memory_is_enough_to_reject() -> None:
    assert _ids() == {"kit_core.E203"}


@pytest.mark.parametrize("backend", ["db", "redis"])
@override_settings(DEBUG=False)
def test_other_backends_are_never_rejected_for_process_reasons(backend: str) -> None:
    with override_settings(KIT_STATE_BACKEND=backend, KIT_STATE_REDIS_URL="redis://x:1/0"):
        assert _ids() == set()


@pytest.mark.parametrize(
    ("env", "argv"),
    [
        ({"WEB_CONCURRENCY": "4"}, ["pytest"]),
        ({"UWSGI_PROCESSES": "2"}, ["pytest"]),
        ({"GUNICORN_CMD_ARGS": "--workers=3 --bind 0:8000"}, ["pytest"]),
        ({}, ["/usr/bin/gunicorn", "app.wsgi", "-w", "2"]),
        ({}, ["uvicorn", "app.asgi:application", "--workers", "4"]),
        ({}, ["gunicorn", "app.wsgi", "-w4"]),  # 붙여 쓴 꼴
        ({}, ["gunicorn", "app.wsgi", "--workers=4"]),
        # `python -m <서버>` 는 argv[0] 이 그 패키지의 __main__.py 다
        ({}, ["/venv/lib/site-packages/gunicorn/__main__.py", "app.wsgi", "-w", "4"]),
        ({}, ["/venv/lib/site-packages/uvicorn/__main__.py", "app:app", "--workers", "4"]),
        ({}, ["/venv/lib/site-packages/hypercorn/__main__.py", "app:app", "-w", "2"]),
    ],
)
@override_settings(DEBUG=True, KIT_STATE_BACKEND="memory")
def test_multiple_processes_are_detected_and_rejected(
    monkeypatch: pytest.MonkeyPatch, env: dict[str, str], argv: list[str]
) -> None:
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(sys, "argv", argv)
    assert multi_process_hint() is not None
    assert _ids() == {"kit_core.E204"}


@pytest.mark.parametrize(
    ("env", "argv"),
    [
        ({"WEB_CONCURRENCY": "1"}, ["pytest"]),
        ({"WEB_CONCURRENCY": "x"}, ["pytest"]),
        ({}, ["gunicorn", "app.wsgi", "-w", "1"]),
        ({}, ["gunicorn", "app.wsgi", "-w1"]),
        ({}, ["gunicorn", "app.wsgi", "--worker-class", "gthread", "--threads", "8"]),
        ({}, ["/venv/lib/site-packages/gunicorn/__main__.py", "app.wsgi"]),
        ({}, ["/home/me/gunicorn-notes/run.py", "-w", "4"]),  # 서버 이름만 닮은 경로
        ({}, ["manage.py", "runserver", "--workers", "9"]),  # 서버 실행 파일이 아니다
    ],
)
def test_one_process_is_not_flagged(
    monkeypatch: pytest.MonkeyPatch, env: dict[str, str], argv: list[str]
) -> None:
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(sys, "argv", argv)
    assert multi_process_hint() is None
