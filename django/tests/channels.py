"""시험용 알림 채널 — 계정 설정(`ADAPTERS`)과 직접 만든 어댑터."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sandcorp_kit.core.ext import AccountRef
from sandcorp_kit.core.outbound import Network
from sandcorp_kit.notify.smtp import SmtpChannel
from sandcorp_kit.notify.solapi import SolapiChannel

SOLAPI_OPTIONS: Mapping[str, object] = {
    "API_KEY": "k",
    "API_SECRET": "s",
    "PF_ID": "PF01",
    "SENDER": "0200000000",
}
SOLAPI_ACCOUNT = AccountRef("notify.channel", "solapi", "default", "solapi-test")
SMTP_ACCOUNT = AccountRef("notify.channel", "smtp", "default", "default")


def adapters(options: Mapping[str, object] = SOLAPI_OPTIONS) -> dict[str, Any]:  # Any: 설정
    """`SANDCORP_KIT["ADAPTERS"]` — 솔라피 기본 계정 하나."""
    return {
        "notify.channel": {
            "solapi": {"default": {"ID": "solapi-test", "TENANTS": "*", "OPTIONS": dict(options)}}
        }
    }


def smtp_channel() -> SmtpChannel:
    return SmtpChannel({}, account=SMTP_ACCOUNT)


def solapi_channel(
    network: Network, options: Mapping[str, object] = SOLAPI_OPTIONS
) -> SolapiChannel:
    """설정과 같은 계정 — 전송기만 가짜 네트워크로."""
    transport = SolapiChannel.transmitter(options, network=network)
    return SolapiChannel(options, account=SOLAPI_ACCOUNT, transport=transport)
