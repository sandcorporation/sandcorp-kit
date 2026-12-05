"""문의함 오류 — 접수 한도(spec/modules/inquiry.md 「스팸 제한」)."""

from __future__ import annotations

from sandcorp_kit.core.errors import Conflict, Transient


class RateLimited(Transient):
    """같은 IP 의 접수가 창 안 한도를 넘었다. `retry_after` = 창이 끝날 때까지 초(`Retry-After`)."""

    code = "rate_limited"
    status = 429


class IdempotencyConflict(Conflict):
    """같은 notify 키가 다른 문의·수신자·본문(또는 모듈 밖의 다른 `related`)으로 이미 쓰였다 —
    메일도 전이도 없다."""

    code = "idempotency_conflict"
    status = 409
