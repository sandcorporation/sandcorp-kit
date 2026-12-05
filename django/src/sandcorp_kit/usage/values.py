"""값 타입 — `Usage`·`Recorded`·`Amounts`·`Reservation`."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal


def krw(usd: Decimal, rate: Decimal) -> str:
    """표시용 원화 — 원 단위 반올림(0.5 올림) 문자열."""
    return str((usd * rate).quantize(Decimal(1), rounding=ROUND_HALF_UP))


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


@dataclass(frozen=True, slots=True)
class Amounts:
    """예약하는 **상한** — 요청 수·토큰(= input + output + cached)·최대 비용(USD, 소수 6자리 올림).

    비용은 입력 추정 × 입력 단가 + `max_tokens` × 출력 단가 같은, 호출이 넘을 수 없는 값이다.
    """

    requests: int = 1
    tokens: int = 0
    cost_usd: Decimal = Decimal(0)

    @property
    def cost_micro(self) -> int:
        """`cost_usd` 의 마이크로달러 정수(카운터 눈금)."""
        from sandcorp_kit.usage.pricing import micro

        return micro(self.cost_usd)

    def as_json(self) -> dict[str, object]:
        step = Decimal("0.000001")
        return {
            "requests": self.requests,
            "tokens": self.tokens,
            "cost_usd": str(self.cost_usd.quantize(step, rounding=ROUND_CEILING)),
        }

    @classmethod
    def from_json(cls, data: dict[str, object]) -> Amounts:
        return cls(
            requests=int(str(data["requests"])),
            tokens=int(str(data["tokens"])),
            cost_usd=Decimal(str(data["cost_usd"])),
        )


@dataclass(frozen=True, slots=True)
class Reservation:
    """`reserve` 가 돌려주는 예약 — `settle`·`release` 에 그대로 넘긴다."""

    id: int
    tenant_id: str
    amounts: Amounts
    expires_at: datetime
