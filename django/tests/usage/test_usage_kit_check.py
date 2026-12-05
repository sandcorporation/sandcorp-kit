"""`kit_check` 와 시작 점검 — `usage.*` Slot 바인딩·`ALLOW_FAKE`·`kit_usage.E001`–`E003`.

성공: fake 를 묶고 `ALLOW_FAKE` 가 켜져 있으면 두 자리(`usage.price_source`·`usage.exporter`) 통과.
거부: `ALLOW_FAKE` 없이 fake 를 묶으면 `kit_core.E152`, 모르는 어댑터는 `kit_core.E151`(종료 1).
설정이 잘못되면(`USAGE` 규칙·캐시 길·경로 표) `manage.py check` 가 `E001`·`E002`·`E003` 으로 막는다.
바인딩이 없으면 두 자리는 비어 있어도 모듈이 뜨고 점검은 통과한다(`required=False`).
"""

from __future__ import annotations

import copy
import io
from typing import Any

import pytest
from django.conf import settings
from django.core.checks import run_checks
from django.core.management import CommandError, call_command
from django.test import override_settings

from tests.usage_helpers import usage_rules

pytestmark = pytest.mark.django_db

SLOTS = ("usage.price_source", "usage.exporter")
FAKES = {"usage.price_source": {"litellm": "fake"}, "usage.exporter": {"prometheus": "fake"}}


def kit(bindings: dict[str, Any], **flags: bool) -> dict[str, Any]:
    conf: dict[str, Any] = dict(copy.deepcopy(settings.SANDCORP_KIT))
    slots = {k: v for k, v in dict(conf.get("SLOTS", {})).items() if k not in SLOTS}
    conf["SLOTS"] = {**slots, **bindings}
    for flag in ("DEMO_MODE", "ALLOW_FAKE", "TESTING"):
        conf[flag] = flags.get(flag, False)
    return conf


def run_check() -> str:
    out, err = io.StringIO(), io.StringIO()
    try:
        call_command("kit_check", stdout=out, stderr=err)
    except CommandError:
        return out.getvalue() + err.getvalue() + "<exit 1>"
    return out.getvalue() + err.getvalue()


def only_usage(shown: str) -> str:
    return "\n".join(line for line in shown.splitlines() if "usage." in line)


def test_fake_bound_with_allow_fake_passes() -> None:
    with override_settings(SANDCORP_KIT=kit(FAKES, ALLOW_FAKE=True)):
        shown = run_check()
    assert only_usage(shown) == ""
    assert "<exit 1>" not in shown


@pytest.mark.parametrize("slot", SLOTS)
def test_fake_without_allow_fake_is_refused_per_slot(slot: str) -> None:
    with override_settings(SANDCORP_KIT=kit({slot: FAKES[slot]})):
        shown = run_check()
    assert f"kit_core.E152 {slot}" in shown
    assert "<exit 1>" in shown


@pytest.mark.parametrize("slot", SLOTS)
def test_unknown_adapter_is_a_structure_error(slot: str) -> None:
    [key] = FAKES[slot]
    with override_settings(SANDCORP_KIT=kit({slot: {key: "pigeon"}}, ALLOW_FAKE=True)):
        shown = run_check()
    assert f"kit_core.E151 {slot}" in shown
    assert "<exit 1>" in shown


def test_no_binding_still_passes() -> None:
    with override_settings(SANDCORP_KIT=kit({}, ALLOW_FAKE=True)):
        shown = run_check()
    assert only_usage(shown) == "" and "<exit 1>" not in shown


def _ids() -> set[str]:
    return {m.id for m in run_checks() if m.id and m.id.startswith("kit_usage.")}


def test_good_config_has_no_usage_errors() -> None:
    with usage_rules():
        assert _ids() == set()


def test_bad_rules_cache_path_and_route_table_are_e001_e002_e003() -> None:
    config = {
        "RULES": [{"key": "x.tenant.day", "limit": -1}],  # 한도는 0 이상 — E001
        "REQUESTS_BACKEND": "redis",  # 모르는 길 — E002
        "HTTP": {"ROUTES": [{"prefix": "api", "call_type": "chat"}]},  # 접두는 `/` 로 — E003
    }
    with usage_rules(config=config):
        assert _ids() == {"kit_usage.E001", "kit_usage.E002", "kit_usage.E003"}
