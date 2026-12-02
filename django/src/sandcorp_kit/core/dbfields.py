"""DB 별 열 정의가 달라지는 필드.

`ExactCharField` — 외부 식별자(발급자 `iss`·주체 `sub`·`client_id`·소셜 회원번호)를
**글자 그대로** 비교하고 저장하는 `CharField`. MySQL 의 기본 collation(`utf8mb4_0900_ai_ci`)은
대소문자·악센트를 무시해 `sub=ALICE` 가 `sub=alice` 로 묶인
다른 사용자로 풀린다. MySQL·MariaDB 에서만 이진 collation 을 붙인다 —
PostgreSQL·SQLite 는 기본이 이미 이진 비교라 열 정의가 그대로다.

Django 의 `db_collation` 은 이름이 백엔드마다 달라 한 모델 정의로 쓸 수 없다(6.1 도 같다).
그래서 collation 을 연결의 DB 종류가 정한다. `db_collation` 을 직접 주면 그 값이 이긴다.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from django.db import NotSupportedError, models
from django.db.backends.base.base import BaseDatabaseWrapper

# NO PAD 이진 비교 — 끝 공백도 다르다고 본다.
# `utf8mb4_bin` 은 PAD SPACE 라 `a` = `a␠` 이므로 쓰지 않는다.
MYSQL_EXACT = "utf8mb4_0900_bin"  # MySQL 8.0.17+
MARIADB_EXACT = "utf8mb4_nopad_bin"  # MariaDB 10.2+ (지원 하한 10.5 에 있다)
# 8.0.17 미만 MySQL 에는 NO PAD 이진이 없다 — 지원하지 않는다.
MYSQL_MIN_VERSION = (8, 0, 17)
UNSUPPORTED_MYSQL = (
    "MySQL {version} 은 지원하지 않는다 — 외부 식별자 열의 NO PAD 이진 "
    "collation(utf8mb4_0900_bin)이 8.0.17 부터 있다. "
    "MySQL 8.0.17 이상이나 MariaDB 10.5 이상을 쓴다."
)


def mysql_version_label(connection: BaseDatabaseWrapper) -> str:
    return ".".join(str(n) for n in connection.mysql_version)  # type: ignore[attr-defined]


def unsupported_mysql(connection: BaseDatabaseWrapper) -> str | None:
    """지원하지 않는 MySQL 이면 까닭, 아니면 None. 정수 튜플로 비교한다(접미사는 Django 가 뗀다)."""
    if connection.vendor != "mysql" or connection.mysql_is_mariadb:  # type: ignore[attr-defined]
        return None
    if connection.mysql_version >= MYSQL_MIN_VERSION:  # type: ignore[attr-defined]
        return None
    return UNSUPPORTED_MYSQL.format(version=mysql_version_label(connection))


def mysql_exact_collation(connection: BaseDatabaseWrapper) -> str:
    """서버의 NO PAD 이진 collation. 지원하지 않는 MySQL 이면 PAD SPACE 로 가지 않고 실패한다."""
    if connection.mysql_is_mariadb:  # type: ignore[attr-defined]
        return MARIADB_EXACT
    problem = unsupported_mysql(connection)
    if problem is not None:
        raise NotSupportedError(problem)
    return MYSQL_EXACT


if TYPE_CHECKING:
    # django-stubs 의 필드는 제네릭(값 타입)이다 — 실행 때는 서브스크립트가 없다.
    _CharBase = models.CharField[str, str]
else:
    _CharBase = models.CharField


class ExactCharField(_CharBase):
    def db_parameters(self, connection: BaseDatabaseWrapper) -> dict[str, str | None]:
        params: dict[str, str | None] = super().db_parameters(connection)
        if connection.vendor == "mysql" and params.get("collation") is None:
            params["collation"] = mysql_exact_collation(connection)
        return params
