"""`KIT_STATE_BACKEND`·`KIT_STATE_BACKENDS` 해석과 시스템 점검(#168)."""

from __future__ import annotations

import pytest
from django.core.checks import run_checks
from django.core.exceptions import ImproperlyConfigured
from django.test import override_settings

from sandcorp_kit.core import state
from sandcorp_kit.core.state import conf


def _ids() -> set[str]:
    return {m.id for m in run_checks() if m.id in {"kit_core.E201", "kit_core.E202"}}


def test_default_is_db_for_every_port() -> None:
    assert conf.resolved() == {"refresh": "db", "lock": "db", "cache": "db"}
    assert _ids() == set()


@override_settings(KIT_STATE_BACKEND="memory", KIT_STATE_BACKENDS={"cache": "redis"})
def test_per_port_override_wins_over_the_base() -> None:
    assert conf.resolved() == {"refresh": "memory", "lock": "memory", "cache": "redis"}


@pytest.mark.parametrize("bad", ["", "Redis", "sqlite", None, 3, ["db"]])
def test_a_bad_base_backend_is_a_system_check_error(bad: object) -> None:
    with override_settings(KIT_STATE_BACKEND=bad):
        assert _ids() == {"kit_core.E201"}
        with pytest.raises(ImproperlyConfigured):
            conf.backend_for("refresh")


@pytest.mark.parametrize(
    "bad",
    [{"cache": "nope"}, {"bogus": "db"}, {"lock": None}, ["cache"], "cache"],
)
def test_bad_overrides_are_a_system_check_error(bad: object) -> None:
    with override_settings(KIT_STATE_BACKENDS=bad):
        assert _ids() == {"kit_core.E202"}


def test_the_store_is_built_once_per_setting_and_reset_drops_it() -> None:
    first = state.refresh_store()
    assert state.refresh_store() is first
    state.reset()
    assert state.refresh_store() is not first
