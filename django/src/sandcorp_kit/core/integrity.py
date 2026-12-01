"""무결성 오류를 제약 이름으로 가리기(spec/modules/core.md 「제약 이름 판정」).

`except IntegrityError` 로 통째로 잡으면 다른 제약(FK·NOT NULL·다른 유일 키)의 오류까지
삼킨다. 예상한 제약 하나만 골라 처리하고 나머지는 그대로 올린다.

DB 별로 이름을 뽑는다:

- PostgreSQL — 드라이버 오류의 `diag.constraint_name`.
- MySQL — 오류 1062 글 `… for key '<표>.<키>'`(8.0 은 표 이름이 앞에 붙는다)의 키 이름.
- SQLite — 글 `UNIQUE constraint failed: <표>.<열>, …` 의 열 묶음을 모델 제약의 열과 맞춘다.
"""

from __future__ import annotations

import re

from django.db import IntegrityError, OperationalError, models

from sandcorp_kit.core.errors import Transient

_MYSQL_DUPLICATE = 1062
_MYSQL_DEADLOCK = 1213
_MYSQL_KEY = re.compile(r"for key '(?:[^'.]+\.)?(?P<key>[^']+)'")
_SQLITE_UNIQUE = re.compile(r"UNIQUE constraint failed: (?P<cols>.+)$")


def _driver_error(error: BaseException) -> BaseException:
    return error.__cause__ if error.__cause__ is not None else error


def constraint_name(error: IntegrityError, model: type[models.Model]) -> str | None:
    """`error` 를 낸 제약 이름. 모르면 None(그대로 올릴 쪽)."""
    cause = _driver_error(error)
    diag = getattr(cause, "diag", None)
    if diag is not None:  # PostgreSQL(psycopg)
        name = getattr(diag, "constraint_name", None)
        return str(name) if name else None
    args: tuple[object, ...] = tuple(getattr(cause, "args", ()))
    if len(args) >= 2 and args[0] == _MYSQL_DUPLICATE:  # MySQL
        found = _MYSQL_KEY.search(str(args[1]))
        return found.group("key") if found else None
    found = _SQLITE_UNIQUE.search(str(cause))
    if found is None:
        return None
    table = model._meta.db_table
    columns: set[str] = set()
    for item in found.group("cols").split(","):
        owner, _, column = item.strip().rpartition(".")
        if owner != table:
            return None
        columns.add(column)
    for constraint in model._meta.constraints:
        if isinstance(constraint, models.UniqueConstraint) and constraint.condition is None:
            names = {str(getattr(model._meta.get_field(f), "column", f)) for f in constraint.fields}
            if names == columns:
                return constraint.name
    return None


def is_violation(error: IntegrityError, model: type[models.Model], name: str) -> bool:
    """`error` 가 `model` 의 제약 `name` 위반인가."""
    return constraint_name(error, model) == name


def deadlock_as_transient(error: OperationalError) -> Transient | None:
    """MySQL 교착(1213)이면 `Transient`(같은 요청 재시도는 하지 않는다). 아니면 None."""
    args: tuple[object, ...] = tuple(getattr(_driver_error(error), "args", ()))
    if args and args[0] == _MYSQL_DEADLOCK:
        return Transient("다른 쓰기와 교착했다 — 다시 시도한다")
    return None
