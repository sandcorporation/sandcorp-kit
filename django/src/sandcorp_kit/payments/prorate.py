"""일할 계산 `prorate` — 순수 함수(spec/modules/payments.md 「일할 계산」, 벡터 `prorate.json`).

기간제(`days`)는 기간 안에서 쓴 날의 비율, 회차제(`used_sessions`)는 쓴 회차의 비율로 **쓴 금액**
(`used`)을 구하고 나머지를 돌려줄 금액(`refundable`)으로 한다. 계산은 정수만 쓴다(부동소수 없음).

- 기간은 **양끝 날짜를 포함**한다(`period_start`·`period_end` 모두 서비스 일). 전체 일수는
  `(end - start) + 1`.
- `effective_at`(해지·중단 날짜)은 **서비스가 끝나는 날**이다 — 그 날 전까지의 날이 쓴 날이다.
  시작일에 해지하면 쓴 날 0, 끝난 다음 날 이후면 전부 쓴 것. 시각이 아니라 날짜(`date`)로 정한다 —
  시간대에 따라 날이 바뀌는 문제는 호출하는 쪽이 해소한다.
- 반올림은 **쓴 금액**에 건다(`Rounding`): 사업자가 가져가는 금액의 단위를 정하는 것이고
  `refundable = amount - used` 라 `used + refundable == amount` 가 항상 성립한다. 반올림 단위·방향은
  업종 정책이라 키트가 기본값을 두지 않는다 — **필수 인자**다. 위약금·학원법 환불 기준 같은 정책은
  이 함수 밖(고객 앱, 데모는 `example/policies.py`)이 정한다.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Literal

Basis = Literal["days", "used_sessions"]
Mode = Literal["floor", "ceil", "half_up"]
_MODES = ("floor", "ceil", "half_up")


@dataclass(frozen=True, slots=True)
class Rounding:
    """쓴 금액을 `unit` 원 단위로 맞춘다. `floor` 내림·`ceil` 올림·`half_up` 반올림(절반은 올림).

    기본값이 없다 — 어느 쪽으로 맞출지는 사업자가 정한다."""

    unit: int
    mode: Mode

    def __post_init__(self) -> None:
        if _whole("반올림 단위", self.unit) < 1:
            raise ValueError("반올림 단위는 1 이상")
        if self.mode not in _MODES:
            raise ValueError(f"반올림 방식은 {_MODES} 중 하나")

    def apply(self, numerator: int, denominator: int) -> int:
        """`numerator / denominator` 를 이 단위·방식으로 맞춘 정수(원)."""
        scaled_num, scaled_den = numerator, denominator * self.unit
        if self.mode == "floor":
            steps = scaled_num // scaled_den
        elif self.mode == "ceil":
            steps = -(-scaled_num // scaled_den)
        else:
            steps = (2 * scaled_num + scaled_den) // (2 * scaled_den)
        return steps * self.unit


@dataclass(frozen=True, slots=True)
class Prorated:
    used: int
    refundable: int

    def as_dict(self) -> dict[str, int]:
        return {"used": self.used, "refundable": self.refundable}


def _whole(name: str, value: object) -> int:
    """정수만 — 실수·불리언은 계산을 실수로 오염시키므로(`used=0.5`) 받지 않는다."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} 은 정수")
    return value


def _day(name: str, value: date) -> date:
    if isinstance(value, datetime):
        raise TypeError(f"{name} 은 날짜(date)다 — 시각(datetime)이 아니다")
    return value


def prorate(
    amount: int,
    period_start: date,
    period_end: date,
    effective_at: date,
    *,
    basis: Basis = "days",
    used: int | None = None,
    total: int | None = None,
    rounding: Rounding,
) -> Prorated:
    """`amount`(기간 전체 금액)를 일할로 나눠 쓴 금액과 돌려줄 금액을 돌려준다."""
    if isinstance(amount, bool) or not isinstance(amount, int) or amount < 0:
        raise ValueError("금액은 0 이상의 정수(원)")
    if basis == "days":
        if used is not None or total is not None:
            raise ValueError("days 기준은 used·total 을 받지 않는다")
        start = _day("period_start", period_start)
        end = _day("period_end", period_end)
        at = _day("effective_at", effective_at)
        if end < start:
            raise ValueError("기간의 끝이 시작보다 앞선다")
        span = (end - start).days + 1
        spent = min(max((at - start).days, 0), span)
    elif basis == "used_sessions":
        if used is None or total is None:
            raise ValueError("used_sessions 기준은 used·total 이 필요하다")
        _whole("used", used)
        _whole("total", total)
        if total < 1 or not 0 <= used <= total:
            raise ValueError("회차는 0 ≤ used ≤ total, total ≥ 1")
        span, spent = total, used
    else:
        raise ValueError(f"모르는 기준: {basis!r}")
    _whole("반올림 단위", rounding.unit)  # Rounding 을 우회해 만든 값도 걸러낸다
    kept = min(rounding.apply(amount * spent, span), amount)
    return Prorated(used=kept, refundable=amount - kept)
