"""단가 대조 — 원천(Slot `usage.price_source`)의 표와 우리 단가표(`USAGE["PRICES"]`)를
**견주기만** 한다.

표를 고치지 않는다. 차이는 셋이다.

- `missing`: 최근 30일 버킷에 나온 모델인데 우리 표에 없다
  (`remote` 는 원천이 아는 단가 — 없으면 None).
- `different`: 양쪽에 있고 입력·출력·캐시 단가 중 하나가 허용 오차(기본 1%)를 넘게 다르다.
- `ours_only`: 우리 표에만 있다(원천이 모른다).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal
from typing import cast

from sandcorp_kit.core.clock import now
from sandcorp_kit.core.errors import InvalidArgs
from sandcorp_kit.usage.conf import usage_settings
from sandcorp_kit.usage.models import UsageBucket
from sandcorp_kit.usage.pricing import Price, price_by_name
from sandcorp_kit.usage.windows import local_date

RECENT_DAYS = 30
DEFAULT_TOLERANCE = Decimal("0.01")


@dataclass(frozen=True, slots=True)
class Missing:
    name: str
    remote: Price | None


@dataclass(frozen=True, slots=True)
class Different:
    name: str
    ours: Price
    theirs: Price


@dataclass(slots=True)
class Diff:
    missing: list[Missing] = field(default_factory=list)
    different: list[Different] = field(default_factory=list)
    ours_only: list[str] = field(default_factory=list)

    def __bool__(self) -> bool:
        return bool(self.missing or self.different or self.ours_only)


def parse_tolerance(text: str) -> Decimal:
    """`1%`·`0.5%`·`0.01` → 비율. 0 이상 1 이하."""
    raw = text.strip()
    try:
        value = Decimal(raw[:-1]) / 100 if raw.endswith("%") else Decimal(raw)
    except ArithmeticError as error:
        raise InvalidArgs("허용 오차가 틀렸다", fields={"tolerance": ["invalid"]}) from error
    if not value.is_finite() or value < 0 or value > 1:
        raise InvalidArgs("허용 오차는 0 이상 1 이하", fields={"tolerance": ["invalid"]})
    return value


def _find(table: Mapping[str, Price], name: str) -> Price | None:
    if name in table:
        return table[name]
    if ":" in name:
        return table.get(name.partition(":")[2])
    return None


def _near(ours: Price, theirs: Price, tolerance: Decimal) -> bool:
    for mine, other in (
        (ours.input, theirs.input),
        (ours.output, theirs.output),
        (ours.cached, theirs.cached),
    ):
        if abs(mine - other) > tolerance * max(abs(mine), abs(other)):
            return False
    return True


def our_table() -> dict[str, Price]:
    raw = cast(Mapping[str, object], usage_settings().get("PRICES", {}))
    table: dict[str, Price] = {}
    for name in raw:
        unit = price_by_name(name)
        if unit is not None:
            table[name] = unit
    return table


def recent_models() -> set[str]:
    """지금 테넌트의 최근 30일 버킷에 나온 모델 이름."""
    since = local_date(now() - timedelta(days=RECENT_DAYS))
    return set(UsageBucket.objects.filter(date__gte=since).values_list("model", flat=True))


def diff(
    remote: Mapping[str, Price], used: set[str], tolerance: Decimal = DEFAULT_TOLERANCE
) -> Diff:
    """`used` 는 최근 버킷의 모델 이름들(테넌트 여럿이면 합쳐서 넘긴다)."""
    ours = our_table()
    found = Diff()
    for name in sorted(used):
        if price_by_name(name) is None:
            found.missing.append(Missing(name, _find(remote, name)))
    for name, mine in sorted(ours.items()):
        theirs = _find(remote, name)
        if theirs is None:
            found.ours_only.append(name)
        elif not _near(mine, theirs, tolerance):
            found.different.append(Different(name, mine, theirs))
    return found
