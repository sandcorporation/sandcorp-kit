"""알림 채널 해석 보존 벡터(`spec/vectors/core/compat/notify-channel/`) — M0.1 X01.

어댑터 이름(smtp·solapi·fake)을 그때 코드의 설정 모양으로 바꿔 돌린다.
"""

from __future__ import annotations

import pytest
from django.core import checks
from django.test import override_settings
from django.utils.module_loading import import_string

from sandcorp_kit.notify.checks import check_sender
from sandcorp_kit.notify.slots import channel
from tests.vectors import Case, cases, load

VECTOR = load("core/compat/notify-channel/resolve.json")


def kit(case: Case) -> dict[str, object]:
    """벡터의 `bind`·`solapi`·`sender` → `SLOTS`·`ADAPTERS`."""
    config: dict[str, object] = {}
    if bind := case.get("bind", {}):
        config["SLOTS"] = {"notify.channel": dict(bind)}
    if case.get("solapi"):
        options = {"API_KEY": "k", "API_SECRET": "s", "PF_ID": "PF01"}
        if case.get("sender"):
            options["SENDER"] = case["sender"]
        account = {"ID": "solapi-test", "OPTIONS": options}
        config["ADAPTERS"] = {"notify.channel": {"solapi": {"default": account}}}
    return config


@pytest.mark.parametrize(
    "case", cases(VECTOR, {"op", "key", "bind", "adapter", "solapi", "sender"})
)
def test_notify_channel_vector(case: Case) -> None:
    with override_settings(SANDCORP_KIT=kit(case)):
        if case["op"] == "resolve":
            if case["expect"] == {"error": "LookupError"}:
                with pytest.raises(LookupError):
                    channel.describe(case["key"])
                return
            assert {"adapter": channel.describe(case["key"]).adapter} == case["expect"]
        elif case["op"] == "capabilities":
            cls = import_string(str(channel.adapters.get(case["adapter"])))
            got = {cap: cap in cls.capabilities for cap in ("lookup", "tracks_delivery")}
            assert got == case["expect"]
        else:
            ids = {m.id for m in check_sender(None) if isinstance(m, checks.CheckMessage)}
            assert {"E001": "kit_notify.E001" in ids} == case["expect"]
