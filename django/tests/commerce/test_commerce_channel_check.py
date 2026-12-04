"""판매 채널 Slot(`commerce.channel`)의 점검 — `kit_check` 가 바인딩·`ALLOW_FAKE` 를 본다.

성공: fake 를 묶고 `ALLOW_FAKE` 가 켜져 있으면 통과하고 그 키로 동기화 작업이 쌓인다.
거부: `ALLOW_FAKE` 없이 fake 를 묶으면 `kit_core.E152`, 모르는 어댑터는 `kit_core.E151`(종료 1).
바인딩이 없으면 암묵 fake 라 점검은 통과하지만 작업은 쌓이지 않는다(`bound_keys` 가 빈 목록).
"""

from __future__ import annotations

import copy
import io
from typing import Any

import pytest
from django.conf import settings
from django.core.management import CommandError, call_command
from django.test import override_settings

from sandcorp_kit.commerce.channel import bound_keys
from sandcorp_kit.core.models import Tenant

pytestmark = pytest.mark.django_db


def kit(binding: dict[str, Any] | None, **flags: bool) -> dict[str, Any]:
    conf: dict[str, Any] = dict(copy.deepcopy(settings.SANDCORP_KIT))
    slots = {k: v for k, v in dict(conf.get("SLOTS", {})).items() if k != "commerce.channel"}
    if binding is not None:
        slots["commerce.channel"] = binding
    conf["SLOTS"] = slots
    for flag in ("DEMO_MODE", "ALLOW_FAKE", "TESTING"):
        conf[flag] = flags.get(flag, False)
    return conf


@pytest.fixture
def hanbit() -> Tenant:
    return Tenant.objects.create(slug="hanbit", name="한빛")


def run_check() -> str:
    out, err = io.StringIO(), io.StringIO()
    try:
        call_command("kit_check", stdout=out, stderr=err)
    except CommandError:
        return out.getvalue() + err.getvalue() + "<exit 1>"
    return out.getvalue() + err.getvalue()


def only_channel(shown: str) -> str:
    return "\n".join(line for line in shown.splitlines() if "commerce.channel" in line)


def test_fake_bound_with_allow_fake_passes_and_queues_work(hanbit: Tenant) -> None:
    with override_settings(SANDCORP_KIT=kit({"market": "fake"}, ALLOW_FAKE=True)):
        shown = run_check()
        assert "<exit 1>" not in shown
        assert "E15" not in only_channel(shown)
        assert bound_keys() == ["market"]


def test_fake_without_allow_fake_is_refused(hanbit: Tenant) -> None:
    with override_settings(SANDCORP_KIT=kit({"market": "fake"})):
        shown = run_check()
    assert "kit_core.E152 commerce.channel" in shown
    assert "<exit 1>" in shown


def test_unknown_adapter_is_a_structure_error(hanbit: Tenant) -> None:
    with override_settings(SANDCORP_KIT=kit({"market": "pigeon"}, ALLOW_FAKE=True)):
        shown = run_check()
        assert bound_keys() == ["market"]  # 잘못된 키도 작업은 쌓여 워커에서 실패로 보인다
    assert "kit_core.E151 commerce.channel" in shown
    assert "<exit 1>" in shown


def test_no_binding_passes_but_queues_nothing(hanbit: Tenant) -> None:
    with override_settings(SANDCORP_KIT=kit(None, ALLOW_FAKE=True)):
        assert "E15" not in only_channel(run_check())
        assert bound_keys() == []
