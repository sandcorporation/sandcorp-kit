"""등록부 이전(M0.1 X03) — 데모 앱 적재·관리 명령·시험 도구 입구."""

from __future__ import annotations

import importlib
import io
import pkgutil
import sys

import booking
import pytest
from booking.mcp_tools import reply_inquiry
from django.core.exceptions import ImproperlyConfigured
from django.core.management import call_command

import sandcorp_kit
from sandcorp_kit.ai import actions
from sandcorp_kit.core.ext import Registry, registries
from sandcorp_kit.core.ext.errors import RegistryConflict
from sandcorp_kit.core.ext.testing import isolated, unsealed
from sandcorp_kit.jobs import registry as jobs
from sandcorp_kit.mcp import registry as mcp

NINE = {
    "mcp.tools",
    "ai.actions",
    "ai.operators",
    "core.outbox.handlers",
    "jobs.jobs",
    "sheets.sheets",
    "core.transitions.machines",
    "core.ops",
    "core.events.subscribers",
}


def _forget(name: str) -> None:
    sys.modules.pop(name, None)


def test_same_tool_name_with_other_handler_fails_app_loading() -> None:
    """앱 `ready`(autodiscover `mcp_tools`)에서 같은 도구 이름·다른 처리 함수 → 적재가 멈춘다.

    `manage.py check`·기동은 `django.setup()` 의 `ready` 에서 이 오류로 끝난다."""
    try:
        with unsealed(), pytest.raises(RegistryConflict, match="reply_inquiry") as raised:
            importlib.import_module("tests.dup_mcp_tools")
    finally:
        _forget("tests.dup_mcp_tools")
    assert isinstance(raised.value, ImproperlyConfigured)
    assert mcp.find("reply_inquiry") is not None
    assert mcp.TOOLS["reply_inquiry"].handler is reply_inquiry


def test_decorator_first_run_after_loading_is_refused() -> None:
    try:
        with pytest.raises(ImproperlyConfigured, match="등록은 앱 적재 때") as raised:
            importlib.import_module("tests.late_job")
    finally:
        _forget("tests.late_job")
    assert not isinstance(raised.value, RegistryConflict)
    assert jobs.get("demo.late") is None


def test_every_kit_and_demo_module_imports_after_loading() -> None:
    """적재 뒤 처음 import 되어 등록하는 모듈이 없다(있으면 위의 봉인 오류로 깨진다)."""
    for package in (sandcorp_kit, booking):
        for found in pkgutil.walk_packages(package.__path__, package.__name__ + "."):
            if ".migrations" not in found.name:
                importlib.import_module(found.name)


def test_jobs_override_clear_has_no_demo_or_mcp_jobs() -> None:
    keys = {job.key for job in jobs.all_jobs()}
    assert {"booking.expire_unpaid", "mcp.purge_confirm_tokens"} <= keys
    with jobs.JOBS.override({}, clear=True):
        assert jobs.all_jobs() == []
        out = io.StringIO()
        call_command("kit_jobs", "list", stdout=out)
        assert "booking.expire_unpaid" not in out.getvalue()
        assert "mcp.purge_confirm_tokens" not in out.getvalue()
    assert {job.key for job in jobs.all_jobs()} == keys


def _noop(*args: object) -> None:
    return None


def test_isolated_drops_test_additions_and_keeps_app_loaded() -> None:
    loaded = {name: list(registry) for name, registry in registries().items()}
    with isolated():
        with unsealed():
            Registry("test.scratch")
            jobs.periodic("demo.scratch", scope="global")(_noop)
            actions.register(actions.Action("demo.scratch", "booking.read", _noop))
        mcp.TOOLS.override({}, clear=True).__enter__()  # 닫지 않아도 isolated() 가 되돌린다
        assert mcp.all_tools() == []
        assert jobs.get("demo.scratch") is not None
        assert "test.scratch" in registries()
    assert jobs.get("demo.scratch") is None
    assert "test.scratch" not in registries()
    with pytest.raises(actions.UnknownAction):
        actions.find("demo.scratch")
    assert {name: list(registry) for name, registry in registries().items()} == loaded


def test_kit_slots_list_shows_every_registry() -> None:
    out = io.StringIO()
    call_command("kit_slots", "list", stdout=out)
    rows = dict(
        line.split("\t")
        for line in out.getvalue().split("registry\tentries\n", 1)[1].splitlines()
        if "\t" in line
    )
    assert rows.keys() >= NINE
    assert all(int(rows[name]) > 0 for name in NINE)
