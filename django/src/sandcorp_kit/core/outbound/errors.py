"""관문 오류 — 거부(바이트 0)와 실패(효과 확실성). spec/modules/core.md 「안전한 외부 HTTP」."""

from __future__ import annotations

from typing import Literal

from sandcorp_kit.core.errors import Rejected, Transient

Reason = Literal[
    "scheme",
    "host",
    "userinfo",
    "port",
    "dns",
    "private_address",
    "origin",
    "credentials",
    "redirect",
]
Stage = Literal["resolve", "connect", "tls", "send", "headers", "body", "decode", "redirect"]
Effect = Literal["none", "possible"]

# 요청 바이트를 쓰기 전 단계 — 여기서 난 실패는 효과가 없다.
BEFORE_BYTES: frozenset[Stage] = frozenset({"resolve", "connect", "tls"})


class OutboundRefused(Rejected):
    """관문이 요청을 보내지 않았다 — 호출 전체에서 요청 바이트가 0 일 때만 난다."""

    code = "outbound_refused"

    def __init__(self, reason: Reason, message: str = "") -> None:
        super().__init__(
            message or f"바깥 요청을 보내지 않는다({reason})", extra={"reason": reason}
        )
        self.reason: Reason = reason


class OutboundFailed(Transient):
    """바깥 요청이 실패했다. `effect=possible` 이면 받는 쪽에서 효과가 났을 수 있다."""

    code = "outbound_failed"

    def __init__(self, stage: Stage, effect: Effect, reason: str = "", message: str = "") -> None:
        extra = {"stage": stage, "effect": effect} | ({"reason": reason} if reason else {})
        super().__init__(message or f"바깥 요청 실패({stage}, {effect})", extra=extra)
        self.stage: Stage = stage
        self.effect: Effect = effect
        self.reason = reason


def effect_of(stage: Stage) -> Effect:
    return "none" if stage in BEFORE_BYTES else "possible"
