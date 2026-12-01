"""데모 시나리오 — 키트·데모 코드의 상태 쓰기가 「옮길 자리」 목록과 같고 E121 이 조용하다."""

import importlib.util
import sys
from pathlib import Path

import pytest
from django.core.checks import run_checks

DJANGO = Path(__file__).resolve().parents[2]


def test_demo_state_writes_match_moves_list(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    spec = importlib.util.spec_from_file_location(
        "check_transitions", DJANGO.parent / "tools/check_transitions.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    monkeypatch.chdir(DJANGO)

    assert module.main(["src", "example"]) == 0, capsys.readouterr().out


def test_demo_has_no_editable_state_admin() -> None:
    assert [m.id for m in run_checks() if m.id == "kit_core.E121"] == []
