"""상태 백엔드 시스템 점검 — 설정이 잘못되면 시작 때 Error 로 거절한다."""

from __future__ import annotations

import importlib.util
import os
import re
import sys
from collections.abc import Sequence
from pathlib import PurePath

from django.apps import AppConfig
from django.conf import settings
from django.core.checks import CheckMessage, Error, register

from sandcorp_kit.core.state import conf
from sandcorp_kit.core.state.redis_backend import MISSING_PACKAGE, MISSING_URL


@register()
def check_state_backend(
    app_configs: Sequence[AppConfig] | None = None, **_: object
) -> list[CheckMessage]:
    return [Error(message, id=code) for code, message in conf.problems()]


# `-w 4`·`-w4`·`--workers 4`·`--workers=4`·`--processes 4`
_WORKER_COUNT = re.compile(r"(?:^|\s)(?:-w\s*|(?:--workers|--processes)(?:=|\s+))(\d+)")
_SERVERS = ("gunicorn", "uvicorn", "hypercorn", "daphne", "granian", "uwsgi")


def _is_server_process(argv0: str) -> bool:
    """실행 파일이 서버(`gunicorn …`)거나 `python -m 서버`(argv[0] 이 그 패키지의 `__main__.py`)."""
    path = PurePath(argv0)
    if any(server in path.name for server in _SERVERS):
        return True
    return path.name == "__main__.py" and path.parent.name in _SERVERS


def multi_process_hint() -> str | None:
    """프로세스가 둘 이상으로 보이면 그 근거. 못 알아내면 None.

    한계: 이 프로세스가 볼 수 있는 단서(환경 변수·실행 인자·uwsgi 모듈)뿐이다. 컨테이너·서버를 따로
    여럿 띄우거나 외부 프로세스 관리자(systemd 인스턴스·쿠버네티스 복제)가 나누는 것은 알 수 없다 —
    그래서 DEBUG 가 아니면 이 단서와 상관없이 거절한다.
    """
    env = os.environ
    for name in ("WEB_CONCURRENCY", "UWSGI_PROCESSES", "UWSGI_WORKERS"):
        if env.get(name, "").isdigit() and int(env[name]) > 1:
            return f"{name}={env[name]}"
    found = _WORKER_COUNT.search(env.get("GUNICORN_CMD_ARGS", ""))
    if found and int(found.group(1)) > 1:
        return f"GUNICORN_CMD_ARGS 의 워커 {found.group(1)}"
    if _is_server_process(sys.argv[0]):
        found = _WORKER_COUNT.search(" ".join(sys.argv[1:]))
        if found and int(found.group(1)) > 1:
            return f"실행 인자의 워커 {found.group(1)}"
    uwsgi = sys.modules.get("uwsgi")
    count = getattr(uwsgi, "numproc", 1)
    if isinstance(count, int) and count > 1:
        return f"uwsgi 프로세스 {count}"
    return None


@register()
def check_memory_backend(
    app_configs: Sequence[AppConfig] | None = None, **_: object
) -> list[CheckMessage]:
    """memory 는 DEBUG 가 아니거나 다중 프로세스가 감지되면 거절한다(E203·E204)."""
    if conf.problems():
        return []
    using = [port for port, backend in conf.resolved().items() if backend == "memory"]
    if not using:
        return []
    ports = "·".join(using)
    if not settings.DEBUG:
        return [
            Error(
                f"상태 백엔드 memory({ports})는 DEBUG 가 켜진 개발·시험에서만 쓴다",
                hint="KIT_STATE_BACKEND 를 db 나 redis 로 둔다.",
                id="kit_core.E203",
            )
        ]
    hint = multi_process_hint()
    if hint is not None:
        return [
            Error(
                f"상태 백엔드 memory({ports})는 프로세스 하나에서만 쓴다 — 다중 프로세스: {hint}",
                hint="워커를 하나로 하거나 KIT_STATE_BACKEND 를 db 나 redis 로 둔다.",
                id="kit_core.E204",
            )
        ]
    return []


@register()
def check_redis_backend(
    app_configs: Sequence[AppConfig] | None = None, **_: object
) -> list[CheckMessage]:
    """redis 를 고른 포트가 있는데 패키지나 주소가 없으면 시작 때 거절한다(E205·E206)."""
    if conf.problems():
        return []
    if "redis" not in conf.resolved().values():
        return []
    found: list[CheckMessage] = []
    if importlib.util.find_spec("redis") is None:
        found.append(Error(MISSING_PACKAGE, id="kit_core.E205"))
    if not conf.redis_url():
        found.append(Error(MISSING_URL, id="kit_core.E206"))
    return found
