"""녹음 고정본은 휠에 실려 기본값으로 쓰인다 — 원본(`spec/vectors/mailbox/recorded/`)과 패키지
사본이 같아야 한다. 휠에 들어가는지는 납품 묶음 시험(`test_mailbox_fake_server_boot.py`)이 본다."""

from __future__ import annotations

import inspect
from pathlib import Path

from sandcorp_kit.mailbox.fake_server import FakeServer
from sandcorp_kit.mailbox.management.commands.kit_mailbox import _recorded_dir
from sandcorp_kit.mailbox.testing import RECORDED
from tests.vectors import VECTORS

ORIGIN = VECTORS / "mailbox" / "recorded"


def _files(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def test_the_packaged_copy_is_the_same_as_the_spec_original() -> None:
    packaged, origin = _files(RECORDED), _files(ORIGIN)
    assert packaged.keys() == origin.keys(), "파일 목록이 다르다"
    assert [name for name in origin if packaged[name] != origin[name]] == [], (
        f"원본을 고쳤으면 사본을 맞춘다: rm -r {RECORDED} && cp -R {ORIGIN} {RECORDED}"
    )
    assert "microsoft/mail-folders.json" in packaged


def test_the_default_recorded_folder_is_the_packaged_one() -> None:
    assert Path(inspect.getfile(FakeServer)).parent / "recorded" == RECORDED
    assert _recorded_dir("") == RECORDED
    assert _recorded_dir("/elsewhere") == Path("/elsewhere")
    assert FakeServer().fakes.recorded["token"]["token_type"] == "Bearer"
