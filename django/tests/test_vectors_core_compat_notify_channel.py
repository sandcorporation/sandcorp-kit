"""알림 채널 해석 보존 벡터(`spec/vectors/core/compat/notify-channel/`) — M0.1 X01.

어댑터 이름(smtp·solapi·fake)을 그때 코드의 설정 모양으로 바꿔 돌린다.
"""

from __future__ import annotations

import pytest
from django.core import checks
from django.test import override_settings

from sandcorp_kit.notify import channels
from sandcorp_kit.notify.checks import check_sender
from tests.vectors import Case, cases, load

VECTOR = load("core/compat/notify-channel/resolve.json")
PATHS = {
    "smtp": "sandcorp_kit.notify.channels.SmtpChannel",
    "solapi": "sandcorp_kit.notify.solapi.SolapiChannel",
    "fake": "sandcorp_kit.notify.channels.FakeChannel",
}
NAMES = {path: name for name, path in PATHS.items()}


def kit(case: Case) -> dict[str, object]:
    notify: dict[str, object] = {}
    bind = case.get("bind", {})
    if bind:
        notify["CHANNELS"] = {key: PATHS[name] for key, name in bind.items()}
    if case.get("solapi"):
        notify["SOLAPI"] = {"API_KEY": "k", "API_SECRET": "s", "PF_ID": "PF01"}
    if case.get("sender"):
        notify["SENDER"] = case["sender"]
    return {"NOTIFY": notify}


@pytest.mark.parametrize(
    "case", cases(VECTOR, {"op", "key", "bind", "adapter", "solapi", "sender"})
)
def test_notify_channel_vector(case: Case) -> None:
    with override_settings(SANDCORP_KIT=kit(case)):
        if case["op"] == "resolve":
            paths = channels.channel_paths()
            if case["key"] not in paths:
                with pytest.raises(LookupError):
                    channels.channel_for(case["key"])
                assert case["expect"] == {"error": "LookupError"}
                return
            assert {"adapter": NAMES[paths[case["key"]]]} == case["expect"]
        elif case["op"] == "capabilities":
            from django.utils.module_loading import import_string

            cls = import_string(PATHS[case["adapter"]])
            got = {"lookup": cls.can_lookup, "tracks_delivery": cls.tracks_delivery}
            assert got == case["expect"]
        else:
            ids = {m.id for m in check_sender() if isinstance(m, checks.CheckMessage)}
            assert {"E001": "kit_notify.E001" in ids} == case["expect"]
