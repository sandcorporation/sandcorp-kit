"""일 버킷 비용 다시 계산 — 단가표를 고친 뒤 지난 날짜의 `cost_usd`·`unpriced_requests` 를 맞춘다.

- 기본은 계획만(`plan` — 쓰기 0). `apply` 가 계획을 쓴다.
- 버킷 합계 토큰으로 한 번 올림한다(호출별 올림의 합과 호출 수 × 10⁻⁶ USD 이내로 다르다).
- `UPDATE … WHERE cost_usd = :읽은 값 AND unpriced_requests = :읽은 값 AND requests = :읽은 값` —
  읽은 뒤 `record` 가 더한 버킷은 덮지 않고 건너뛴 수로 보고한다(다시 돌리면 된다).
- **카운터는 건드리지 않는다**(버킷은 보고용 — 한도는 그때 센 값 그대로).
- `source="import"` 버킷과 `complete=False` 버킷은 건너뛴다(토큰 열이 없던 행은 단가로 다시 셀 수
  없다). `estimated_cost_usd`·토큰·요청 수는 그대로다. 한도(`usage.check`)를 호출하지 않는다.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from django.db import transaction

from sandcorp_kit.core.scoped import scoped_update
from sandcorp_kit.usage.models import UsageBucket
from sandcorp_kit.usage.pricing import cost, price_by_name
from sandcorp_kit.usage.values import Usage

ops_log = logging.getLogger("sandcorp_kit.ops")
_ZERO = Decimal(0)


@dataclass(frozen=True, slots=True)
class Change:
    """바뀔 버킷 하나 — `read_*` 는 읽은 값(쓸 때의 조건)."""

    pk: int
    day: date
    call_type: str
    model: str
    read_cost: Decimal
    read_unpriced: int
    read_requests: int
    new_cost: Decimal
    new_unpriced: int

    @property
    def delta(self) -> Decimal:
        return self.new_cost - self.read_cost


@dataclass(slots=True)
class Plan:
    scanned: int = 0
    skipped_import: int = 0
    changes: list[Change] = field(default_factory=list)

    @property
    def total_delta(self) -> Decimal:
        return sum((change.delta for change in self.changes), _ZERO)


@dataclass(slots=True)
class Applied:
    updated: int = 0
    changed_since_read: int = 0


def plan(start: date, end: date) -> Plan:
    """지금 테넌트의 `[start, end]` 버킷을 읽어 바뀔 것을 계획한다 — 쓰지 않는다."""
    found = Plan()
    rows = UsageBucket.objects.filter(date__gte=start, date__lte=end).order_by("date", "pk")
    for row in rows:
        found.scanned += 1
        if row.source == "import" or not row.complete:
            found.skipped_import += 1
            continue
        unit = price_by_name(row.model)
        if unit is None:
            new_cost, new_unpriced = _ZERO, row.requests
        else:
            new_cost = cost(unit, Usage(row.input_tokens, row.output_tokens, row.cached_tokens))
            new_unpriced = 0
        if new_cost == row.cost_usd and new_unpriced == row.unpriced_requests:
            continue
        found.changes.append(
            Change(
                row.pk,
                row.date,
                row.call_type,
                row.model,
                row.cost_usd,
                row.unpriced_requests,
                row.requests,
                new_cost,
                new_unpriced,
            )
        )
    return found


def apply(computed: Plan) -> Applied:
    """계획을 쓴다 — 버킷마다 조건부 UPDATE 한 문장(`UsageCounter` 는 건드리지 않는다)."""
    done = Applied()
    for change in computed.changes:
        with transaction.atomic():
            rows = UsageBucket.objects.filter(
                pk=change.pk,
                cost_usd=change.read_cost,
                unpriced_requests=change.read_unpriced,
                requests=change.read_requests,
            )
            wrote = scoped_update(  # transitions: not-target UsageBucket — 합계 열
                rows, cost_usd=change.new_cost, unpriced_requests=change.new_unpriced
            )
        if wrote:
            done.updated += 1
        else:
            done.changed_since_read += 1
    ops_log.info(
        "사용량 버킷 다시 계산 updated=%s changed_since_read=%s",
        done.updated,
        done.changed_since_read,
    )
    return done
