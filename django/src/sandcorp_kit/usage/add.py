"""원자 더하기 — 읽고 더하고 쓰지 않는다(spec/modules/usage.md 「더하기」).

1. `UPDATE … SET n = n + :d WHERE <키>` — 영향 1행이면 끝.
2. 0행이면 행이 없는 것이므로 세이브포인트 안에서 `INSERT`(첫 값).
3. 유일 제약 위반(동시에 다른 호출이 먼저 만듦)이면 세이브포인트만 롤백하고 1 을 한 번 더 한다.

DB 안의 식이라 PostgreSQL·MySQL·SQLite 어디서든 동시 호출의 합이 맞고 `ON CONFLICT`·
`ON DUPLICATE KEY` 문법에 기대지 않는다. **교착·잠금 시간 초과는 여기서 다시 시도하지
않는다** — `lock_to_transient` 가 `Transient` 로 올린다(교착으로 롤백된 트랜잭션은 통째로 다시
해야 하고 그 재시작은 최상위 트랜잭션을 연 쪽의 일이다).
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from decimal import Decimal

from django.db import IntegrityError, OperationalError, models, transaction
from django.db.models import F

from sandcorp_kit.core.errors import Transient
from sandcorp_kit.core.integrity import is_violation
from sandcorp_kit.core.models import TenantScoped
from sandcorp_kit.core.scoped import scoped_update

Number = int | Decimal

# PostgreSQL: 40P01 교착, 40001 직렬화 실패, 55P03 잠금 시간 초과. MySQL: 1213 교착, 1205 시간 초과.
_PG_LOCK_STATES = frozenset({"40P01", "40001", "55P03"})
_MYSQL_LOCK_CODES = frozenset({1213, 1205})


def is_lock_conflict(error: BaseException) -> bool:
    """교착·잠금 시간 초과인가(다시 하면 될 수 있는 DB 오류)."""
    cause = error.__cause__ if error.__cause__ is not None else error
    diag = getattr(cause, "diag", None)
    state = getattr(cause, "sqlstate", None) or getattr(diag, "sqlstate", None)
    if isinstance(state, str) and state in _PG_LOCK_STATES:
        return True
    args: tuple[object, ...] = tuple(getattr(cause, "args", ()))
    return bool(args) and args[0] in _MYSQL_LOCK_CODES


@contextmanager
def lock_to_transient() -> Iterator[None]:
    """안의 DB 교착·잠금 시간 초과를 `Transient`(503)로 올린다 — 모듈 안에서 다시 하지 않는다."""
    try:
        yield
    except OperationalError as error:
        if is_lock_conflict(error):
            raise Transient("다른 쓰기와 잠금이 겹쳤다 — 처음부터 다시 시도한다") from error
        raise


def _unique_name(model: type[models.Model]) -> str:
    for constraint in model._meta.constraints:
        if isinstance(constraint, models.UniqueConstraint):
            return constraint.name
    raise TypeError(f"{model.__name__}: 유일 제약이 없다")


def _bump(
    model: type[TenantScoped], key: Mapping[str, object], deltas: Mapping[str, Number]
) -> bool:
    rows = model._default_manager.filter(**key)
    changes = {name: F(name) + by for name, by in deltas.items()}
    return bool(scoped_update(rows, **changes))  # transitions: not-target UsageBucket — 합계 열


def _insert(
    model: type[TenantScoped],
    key: Mapping[str, object],
    deltas: Mapping[str, Number],
    defaults: Mapping[str, object],
) -> bool:
    """세이브포인트 안 `INSERT`. 같은 키를 다른 호출이 먼저 만들었으면 거짓."""
    try:
        with transaction.atomic():
            model._default_manager.create(  # transitions: not-target UsageBucket — 합계 열
                **key, **defaults, **deltas
            )
    except IntegrityError as error:
        if is_violation(error, model, _unique_name(model)):
            return False
        raise
    return True


def add(
    model: type[TenantScoped],
    key: Mapping[str, object],
    deltas: Mapping[str, Number],
    *,
    defaults: Mapping[str, object] | None = None,
) -> None:
    """`key` 가 가리키는 행의 `deltas` 칸에 더한다(없으면 `deltas` 를 첫 값으로 만든다).

    `defaults` 는 새로 만들 때만 쓰는 값(예: 창 끝). 부르는 쪽이 `lock_to_transient` 를 건다.
    """
    if _bump(model, key, deltas):
        return
    if _insert(model, key, deltas, defaults or {}):
        return
    if not _bump(
        model, key, deltas
    ):  # 지우는 쪽이 없다(버킷은 지우지 않고 카운터는 창이 끝난 뒤만)
        raise Transient("더할 행이 사라졌다 — 다시 시도한다")
