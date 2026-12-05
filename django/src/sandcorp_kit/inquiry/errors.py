"""문의함 오류 — 접수 한도(spec/modules/inquiry.md 「스팸 제한」)."""

from __future__ import annotations

from sandcorp_kit.core.errors import Transient


class RateLimited(Transient):
    """같은 IP 의 접수가 창 안 한도를 넘었다. `retry_after` = 창이 끝날 때까지 초(`Retry-After`)."""

    code = "rate_limited"
    status = 429
