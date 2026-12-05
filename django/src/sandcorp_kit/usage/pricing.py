"""단가 — `USAGE["PRICES"]`(spec/modules/usage.md 「단가표」).

`{"<provider>:<model>": {"input", "output", "cached"}}`, USD / 100만 토큰(`cached` 없으면
`input`). 조회는 `provider:model` → `model` 순서. **모르는 모델은 비용 0 이 아니라 `None`** 이다.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import ROUND_CEILING, Decimal, InvalidOperation
from typing import cast

from sandcorp_kit.core.errors import KitConfigError
from sandcorp_kit.usage.conf import usage_settings
from sandcorp_kit.usage.values import Usage

_PER = Decimal(1_000_000)
_STEP = Decimal("0.000001")


@dataclass(frozen=True, slots=True)
class Price:
    """USD / 100만 토큰. 세 칸은 서로 겹치지 않는 토큰(입력·출력·캐시에서 읽은 입력)의 단가."""

    input: Decimal
    output: Decimal
    cached: Decimal


def price(model: str, provider: str | None = None) -> Price | None:
    """`provider:model` → `model` 순서로 찾는다. 표에 없으면 `None`(비용을 모른다)."""
    table = cast(Mapping[str, Mapping[str, object]], usage_settings().get("PRICES", {}))
    names = [f"{provider}:{model}", model] if provider else [model]
    for name in names:
        row = table.get(name)
        if row is not None:
            return _price_of(name, row)
    return None


def price_by_name(name: str) -> Price | None:
    """`provider:model` 이름 하나로 찾는다 — 이름 그대로 → `:` 뒤의 모델 이름 순서."""
    unit = price(name)
    if unit is None and ":" in name:
        provider, _, model = name.partition(":")
        unit = price(model, provider)
    return unit


def micro(amount: Decimal) -> int:
    """USD → 마이크로달러(10⁻⁶ USD) 정수 — 카운터가 비용을 세는 눈금. 소수 6자리 아래는 올린다."""
    return int((amount * _PER).to_integral_value(rounding=ROUND_CEILING))


def _price_of(name: str, row: Mapping[str, object]) -> Price:
    try:
        given = Decimal(str(row["input"]))
        unit = Price(
            given,
            Decimal(str(row["output"])),
            Decimal(str(row.get("cached", given))),
        )
    except (KeyError, InvalidOperation) as error:
        raise KitConfigError(f"USAGE['PRICES'][{name!r}]: input·output 가 숫자여야 한다") from error
    if not all(n.is_finite() and n >= 0 for n in (unit.input, unit.output, unit.cached)):
        raise KitConfigError(
            f"USAGE['PRICES'][{name!r}]: input·output·cached 는 유한한 0 이상의 수여야 한다"
        )
    return unit


def table_problems() -> list[str]:
    """`USAGE["PRICES"]` 의 틀린 항목 — 시작 점검(`kit_usage.E005`)과 조회가 같은 검사를 쓴다."""
    table = cast(Mapping[str, Mapping[str, object]], usage_settings().get("PRICES", {}))
    found: list[str] = []
    for name, row in table.items():
        try:
            _price_of(str(name), row)
        except KitConfigError as error:
            found.append(str(error))
    return found


def cost(unit: Price, usage: Usage) -> Decimal:
    """호출 하나의 USD 비용 — `(in × p_in + out × p_out + cached × p_cached) / 10⁶` 을
    소수 6자리로 올린다."""
    total = usage.input * unit.input + usage.output * unit.output + usage.cached * unit.cached
    return (total / _PER).quantize(_STEP, rounding=ROUND_CEILING)
