"""redis 를 골랐는데 쓸 수 없을 때 — 시작 때 분명한 오류(#168)."""

from __future__ import annotations

import sys

import pytest
from django.core.checks import run_checks
from django.test import override_settings

from sandcorp_kit.core import state
from sandcorp_kit.core.state.redis_backend import (
    MISSING_PACKAGE,
    MISSING_URL,
    StateBackendUnavailable,
    connect,
)


def _ids() -> set[str]:
    return {m.id for m in run_checks() if m.id in {"kit_core.E205", "kit_core.E206"}}


@pytest.fixture
def no_redis_package(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "redis", None)  # import redis 가 ImportError


@override_settings(KIT_STATE_BACKEND="redis", KIT_STATE_REDIS_URL="redis://x.test:6379/0")
def test_missing_package_is_a_system_check_error_and_a_clear_runtime_error(
    no_redis_package: None,
) -> None:
    assert _ids() == {"kit_core.E205"}
    state.reset()
    with pytest.raises(StateBackendUnavailable, match=r"sandcorp-kit\[redis\]"):
        state.refresh_store()
    with pytest.raises(StateBackendUnavailable, match="redis 패키지"):
        connect("redis://x.test:6379/0")
    assert "redis 패키지" in MISSING_PACKAGE
    state.reset()


@override_settings(KIT_STATE_BACKEND="redis", KIT_STATE_REDIS_URL="")
def test_missing_url_is_a_system_check_error() -> None:
    assert "kit_core.E206" in _ids()
    with pytest.raises(StateBackendUnavailable, match="KIT_STATE_REDIS_URL"):
        connect("")
    assert "KIT_STATE_REDIS_URL" in MISSING_URL


@override_settings(KIT_STATE_BACKEND="db")
def test_db_and_memory_do_not_need_the_package(no_redis_package: None) -> None:
    assert _ids() == set()
    state.reset()
    assert state.refresh_store() is not None
    state.reset()
