"""임대 주인 조건·연장(M0.2 ② 임대 표, E2 #81).

주인 조건 = 주인 표지(집을 때의 `attempts`) AND 마감(`locked_until >= now`). `now` 는 쓰는 순간에
다시 얻는다 — 묶음을 집을 때 한 번 얻은 시각으로 뒤쪽 행을 판단하지 않는다. 다시 집기 조건
(`locked_until < now`)의 여집합이라 어느 순간에도 주인은 하나다(정각은 아직 주인 몫).

- `held` — 끝 쓰기·재시도 쓰기의 guard.
- `renew` — 행을 처리하기(보내기·본문) 직전에 임대를 확인하고 연장한다. 거짓이면 손대지 않는다.
- `expired` — 다시 잡기 조건: 처리중 행의 마감이 지났다(`held` 의 여집합). 집기 질의(Outbox·
  JobRun)와 AI 걸림·제안의 다시 잡기가 같은 식을 쓴다.
- `take_over` — 마감이 지난 처리중 행을 다시 잡는다(마감을 새로, `attempts` 하나 올림 =
  새 주인 표지).
- `keep` — 묶음에서 아직 차례가 오지 않은 행의 임대를 이어 준다(앞 행이 오래 걸려도 뒤쪽 행이
  만료돼 남에게 다시 집히지 않게). 이미 만료됐거나 남이 집은 행은 그대로 둔다.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Sequence
from datetime import datetime, timedelta
from functools import reduce
from operator import or_
from typing import Any

from django.db import models
from django.db.models import F, Q

from sandcorp_kit.core.clock import now
from sandcorp_kit.core.scoped import update_rows

FIELD = "locked_until"


def held(mark: Q, at: datetime | None = None, *, field: str = FIELD, strict: bool = False) -> Q:
    """주인 조건 — 표지가 맞고 임대가 아직 살아 있다. `field` 는 마감 열(AI 는 `lease_until`).
    마감 정각이 주인 몫이면(`>=`, 기본) 다시 잡기는 `< now`(`expired`), 정각에 다시 잡을 수 있는
    임대(ImportJob 확정)면 `strict=True`(`>`)다 — 어느 쪽이든 다시 잡기 조건의 여집합이다."""
    return mark & Q(**{f"{field}__{'gt' if strict else 'gte'}": at or now()})


def expired(status: str, at: datetime, *, field: str = FIELD) -> Q:
    """다시 잡기 조건 — 처리중(`status`) 이고 임대 마감이 `at` 보다 앞이다(정각은 아직 주인 몫)."""
    return Q(status=status, **{f"{field}__lt": at})


def take_over(
    qs: models.QuerySet[Any] | models.Manager[Any],  # Any: 모델마다 다른 QuerySet
    pk: object,
    status: str,
    *,
    at: datetime,
    until: datetime,
    field: str = FIELD,
) -> int:
    """임대가 끝난 `status` 행을 다시 잡는다 — 마감을 `until` 로, `attempts` 를 하나 올린다.
    바뀐 행 수(0 이면 남이 먼저 잡았거나 아직 임대가 살아 있다)."""
    return update_rows(
        qs.filter(Q(pk=pk) & expired(status, at, field=field)),
        **{field: until, "attempts": F("attempts") + 1},
    )


def renew(
    qs: models.QuerySet[Any] | models.Manager[Any],  # Any: 모델마다 다른 QuerySet
    pk: object,
    mark: Q,
    length: timedelta,
    *,
    field: str = FIELD,
) -> datetime | None:
    """지금 주인이면 마감을 `now + length` 로 늘리고 그 마감을, 아니면 None 을 돌려준다."""
    at = now()
    until = at + length
    changed = _update(qs.filter(Q(pk=pk) & held(mark, at, field=field)), until, field)
    return until if changed else None


def turns[T](batch: Sequence[T]) -> Iterator[tuple[T, Sequence[T]]]:
    """묶음을 차례대로 — (이번 행, 아직 차례가 오지 않은 남은 행들). 남은 행의 임대는 `keep` 으로
    이어 준다(앞 행이 오래 걸려도 남에게 다시 집히지 않게) — 워커·jobs 가 같은 꼴을 쓴다."""
    for index, item in enumerate(batch):
        yield item, batch[index + 1 :]


def keep(
    qs: models.QuerySet[Any] | models.Manager[Any],  # Any: 모델마다 다른 QuerySet
    rows: Iterable[tuple[object, Q, timedelta]],
    *,
    field: str = FIELD,
) -> int:
    """(pk, 표지, 길이) 행들의 임대를 지금부터 다시 잰다 — 길이마다 UPDATE 하나. 늘린 행 수."""
    at = now()
    by_length: dict[timedelta, list[Q]] = {}
    for pk, mark, length in rows:
        by_length.setdefault(length, []).append(Q(pk=pk) & mark)
    changed = 0
    for length, marks in by_length.items():
        mine = reduce(or_, marks)
        changed += _update(qs.filter(mine & Q(**{f"{field}__gte": at})), at + length, field)
    return changed


def _update(
    target: models.QuerySet[Any],  # Any: 모델마다 다름
    until: datetime,
    field: str,
) -> int:
    return update_rows(target, **{field: until})
