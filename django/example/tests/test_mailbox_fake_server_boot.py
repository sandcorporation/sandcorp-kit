"""`kit_mailbox fake-server` 가 `--recorded` 없이 뜬다 — 녹음 고정본이 설치된 패키지에 실려 있다.
납품 묶음(휠만 깐 고객 저장소) 안에서는 휠에 실렸는지를 본다."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

MANAGE = Path(__file__).resolve().parents[1] / "manage.py"


def test_fake_server_boots_with_the_recorded_folder_of_the_installed_package() -> None:
    env = {**os.environ, "DEMO_MODE": "1", "DJANGO_SETTINGS_MODULE": "config.settings"}
    server = subprocess.Popen(
        [sys.executable, str(MANAGE), "kit_mailbox", "fake-server", "--port", "0"],
        cwd=MANAGE.parent,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert server.stdout is not None
        first = server.stdout.readline()  # 뜨면 첫 줄이 나온다 — 못 뜨면 닫혀 빈 줄
        assert first.startswith("fake-server http://127.0.0.1:"), first + (
            server.stderr.read() if server.poll() is not None and server.stderr else ""
        )
    finally:
        server.terminate()
        server.wait(timeout=5)
        for pipe in (server.stdout, server.stderr):
            if pipe is not None:
                pipe.close()
