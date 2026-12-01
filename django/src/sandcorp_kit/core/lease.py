"""임대 주인 조건·연장(M0.2 ② 임대 표, E2 #81).

주인 조건 = 주인 표지(집을 때의 `attempts`) AND 마감(`locked_until >= now`). `now` 는 쓰는 순간에
다시 얻는다 — 묶음을 집을 때 한 번 얻은 시각으로 뒤쪽 행을 판단하지 않는다. 다시 집기 조건
(`locked_until < now`)의 여집합이라 어느 순간에도 주인은 하나다(정각은 아직 주인 몫).

- `held` — 끝 쓰기·재시도 쓰기의 guard.
- `renew` — 행을 처리하기(보내기·본문) 직전에 임대를 확인하고 연장한다. 거짓이면 손대지 않는다.
- `keep` — 묶음에서 아직 차례가 오지 않은 행의 임대를 이어 준다(앞 행이 오래 걸려도 뒤쪽 행이
  만료돼 남에게 다시 집히지 않게). 이미 만료됐거나 남이 집은 행은 그대로 둔다.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime, timedelta
from functools import reduce
from operator import or_
from typing import Any

from django.db import models
from django.db.models import Q

from sandcorp_kit.core.clock import now
from sandcorp_kit.core.models import TenantScoped
from sandcorp_kit.core.scoped import scoped_update

FIELD = "locked_until"


def held(mark: Q, at: datetime | None = None, *, field: str = FIELD) -> Q:
    """주인 조건 — 표지가 맞고 임대가 아직 살아 있다. `field` 는 마감 열(AI 는 `lease_until`)."""
    return mark & Q(**{f"{field}__gte": at or now()})


def renew(
    qs: models.QuerySet[Any] | models.Manager[Any],  # Any: 모델마다 다른 QuerySet
    pk: object,
    mark: Q,
    length: timedelta,
) -> datetime | None:
    """지금 주인이면 마감을 `now + length` 로 늘리고 그 마감을, 아니면 None 을 돌려준다."""
    at = now()
    until = at + length
    changed = _update(qs.filter(Q(pk=pk) & held(mark, at)), until)
    return until if changed else None


def keep(
    qs: models.QuerySet[Any] | models.Manager[Any],  # Any: 모델마다 다른 QuerySet
    rows: Iterable[tuple[object, Q, timedelta]],
) -> int:
    """(pk, 표지, 길이) 행들의 임대를 지금부터 다시 잰다 — 길이마다 UPDATE 하나. 늘린 행 수."""
    at = now()
    by_length: dict[timedelta, list[Q]] = {}
    for pk, mark, length in rows:
        by_length.setdefault(length, []).append(Q(pk=pk) & mark)
    changed = 0
    for length, marks in by_length.items():
        mine = reduce(or_, marks)
        changed += _update(qs.filter(mine & Q(**{f"{FIELD}__gte": at})), at + length)
    return changed


def _update(target: models.QuerySet[Any], until: datetime) -> int:  # Any: 모델마다 다름
    if issubclass(target.model, TenantScoped):
        return scoped_update(target, locked_until=until)
    return target.update(locked_until=until)  # check_tenancy: allow — 테넌트 아닌 모델만(위 갈래)
