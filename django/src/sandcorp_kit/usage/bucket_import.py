"""`usage.import_buckets` — 앱의 옛 일 버킷 행을 옮겨 넣는다(spec/modules/usage.md 「이식」).

**넣기만 한다** — 이미 있는 키(`date`·`subject`·`call_type`·`model`)가 하나라도 있으면(받은 행끼리
겹쳐도) `Conflict` 로 통째로 취소하고 하나도 쓰지 않는다.
들어온 행은 `source="import"` 이고, 요청 수·
토큰 열을 모두 받았을 때만 `complete=True` 다(비용만 있던 옛 행은 거짓 — 토큰 0 은 「모름」).
`recompute` 는 수입 행을 건너뛴다. **카운터는 건드리지 않는다**(옛 기록은 한도에 들어가지 않는다).
컷오버 날(`before`)부터는 `record` 가 쓰므로 그 날 이후 행은 거절한다.

데이터 마이그레이션이 부르는 시스템 입구다 — 지금 테넌트 문맥 안에서, 한도·권한 없이 쓴다.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from django.db import IntegrityError, transaction
from django.db.models import Q

from sandcorp_kit.core.errors import Conflict
from sandcorp_kit.core.integrity import is_violation
from sandcorp_kit.core.scoped import scoped_bulk_create
from sandcorp_kit.usage import validation
from sandcorp_kit.usage.models import UsageBucket

SOURCE_IMPORT = "import"
_CHUNK = 200


@dataclass(frozen=True, slots=True)
class BucketRow:
    """옮길 행 하나. 토큰·요청 수 열이 없으면 `None` — 0 으로 넣고 `complete=False` 로 표시한다."""

    date: date
    call_type: str
    model: str
    cost_usd: Decimal
    subject: str = ""
    unpriced_requests: int = 0
    requests: int | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    cached_tokens: int | None = None

    @property
    def complete(self) -> bool:
        return None not in (
            self.requests,
            self.input_tokens,
            self.output_tokens,
            self.cached_tokens,
        )


def _key(row: BucketRow) -> tuple[date, str, str, str]:
    return (row.date, row.subject, row.call_type, row.model)


def _check(row: BucketRow, before: date | None) -> None:
    validation.check_names(row.call_type, row.model, row.model, row.subject)
    numbers = (
        row.unpriced_requests,
        row.requests or 0,
        row.input_tokens or 0,
        row.output_tokens or 0,
        row.cached_tokens or 0,
    )
    if min(numbers) < 0 or not row.cost_usd.is_finite() or row.cost_usd < 0:
        raise validation.invalid("rows", "invalid", "수·비용은 0 이상")
    if before is not None and row.date >= before:
        raise validation.invalid("rows", "after_cutover", "컷오버 날 이후의 행은 받지 않는다")


def _existing(keys: list[tuple[date, str, str, str]]) -> bool:
    for start in range(0, len(keys), _CHUNK):
        part = keys[start : start + _CHUNK]
        query = Q()
        for day, subject, call_type, model in part:
            query |= Q(date=day, subject=subject, call_type=call_type, model=model)
        if UsageBucket.objects.filter(query).exists():
            return True
    return False


def import_buckets(rows: Iterable[BucketRow], *, before: date | None = None) -> int:
    """행을 넣고 넣은 수를 돌려준다. 겹치는 키가 하나라도 있으면 `Conflict`(하나도 쓰지 않음)."""
    given = list(rows)
    for row in given:
        _check(row, before)
    keys = [_key(row) for row in given]
    if len(set(keys)) != len(keys):
        raise Conflict("받은 행끼리 키가 겹친다")
    try:
        with transaction.atomic():
            if _existing(keys):
                raise Conflict("이미 있는 버킷 키가 있다 — 통째로 취소한다")
            scoped_bulk_create(
                UsageBucket,
                [
                    UsageBucket(
                        date=row.date,
                        subject=row.subject,
                        call_type=row.call_type,
                        model=row.model,
                        requests=row.requests or 0,
                        input_tokens=row.input_tokens or 0,
                        output_tokens=row.output_tokens or 0,
                        cached_tokens=row.cached_tokens or 0,
                        cost_usd=row.cost_usd,
                        unpriced_requests=row.unpriced_requests,
                        source=SOURCE_IMPORT,
                        complete=row.complete,
                    )
                    for row in given
                ],
            )
    except IntegrityError as error:  # 확인과 쓰기 사이에 다른 쪽이 같은 키를 만들었다
        if is_violation(error, UsageBucket, "kit_usage_bucket_key"):
            raise Conflict("이미 있는 버킷 키가 있다 — 통째로 취소한다") from error
        raise
    return len(given)
