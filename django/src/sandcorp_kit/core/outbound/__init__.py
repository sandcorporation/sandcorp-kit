"""안전한 외부 HTTP(SSRF 관문) — spec/modules/core.md 「안전한 외부 HTTP」, design.md §4 M0.2 ③.

키트에서 바깥으로 나가는 HTTP 는 모두 전송기(`public`·`configured`)를 거친다.
"""

from sandcorp_kit.core.outbound.address import allowed, check, parse
from sandcorp_kit.core.outbound.errors import OutboundFailed, OutboundRefused
from sandcorp_kit.core.outbound.transport import (
    FormField,
    Header,
    Reply,
    Signer,
    Target,
    Transmitter,
    configured,
    public,
)
from sandcorp_kit.core.outbound.wire import Limits, Network, ResolverPool

__all__ = [
    "FormField",
    "Header",
    "Limits",
    "Network",
    "OutboundFailed",
    "OutboundRefused",
    "Reply",
    "ResolverPool",
    "Signer",
    "Target",
    "Transmitter",
    "allowed",
    "check",
    "configured",
    "parse",
    "public",
]
