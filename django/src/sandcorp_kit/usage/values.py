"""값 타입 — `Usage`·`Recorded`."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal


@dataclass(frozen=True, slots=True)
class Usage:
    """호출 하나의 토큰. 세 칸은 서로 겹치지 않는다(`cached` 는 캐시에서 읽은 입력)."""

    input: int = 0
    output: int = 0
    cached: int = 0

    @property
    def tokens(self) -> int:
        return self.input + self.output + self.cached


@dataclass(frozen=True, slots=True)
class Recorded:
    """`record` 의 결과. 단가를 몰라 비용을 더하지 못했으면 `cost_usd=None`·`unpriced=True`."""

    cost_usd: Decimal | None
    unpriced: bool
