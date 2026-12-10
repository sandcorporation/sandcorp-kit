"""`kit_mailbox fake-server` 의 기본 녹음 고정본은 설치된 패키지에 실려 있다 — `--recorded` 없이
뜬다. 납품 묶음(휠만 깐 고객 저장소) 안에서는 휠에 실렸는지를 본다.

새 프로세스를 띄우면 시험 하나가 CPU 1초를 넘으므로(Django 시동) 프로세스 안에서 같은 길을 탄다:
명령이 `--recorded` 가 비었을 때 고르는 폴더와 `serve()` 가 소켓을 여는 데까지."""

from __future__ import annotations

from pathlib import Path

from sandcorp_kit.mailbox import testing
from sandcorp_kit.mailbox.fake_server import FakeServer, serve
from sandcorp_kit.mailbox.management.commands.kit_mailbox import _recorded_dir


def test_fake_server_boots_with_the_recorded_folder_of_the_installed_package() -> None:
    assert _recorded_dir("") == testing.RECORDED
    installed = Path(testing.__file__).resolve().parent / "recorded"
    assert installed == testing.RECORDED
    assert (installed / "microsoft" / "message.json").is_file()
    http = serve(FakeServer(_recorded_dir("")), "127.0.0.1", 0)
    try:
        host, port = http.server_address[:2]
        assert (host, port > 0) == ("127.0.0.1", True)
    finally:
        http.server_close()
