"""DB 별 열 정의가 달라지는 필드.

`ExactCharField` — 외부 식별자(발급자 `iss`·주체 `sub`·`client_id`·소셜 회원번호)를
**글자 그대로** 비교하고 저장하는 `CharField`. MySQL 의 기본 collation(`utf8mb4_0900_ai_ci`)은
대소문자·악센트를 무시해 `sub=ALICE` 가 `sub=alice` 로 묶인
다른 사용자로 풀린다. MySQL 에서만 이진 collation 을 붙인다 —
PostgreSQL·SQLite 는 기본이 이미 이진 비교라 열 정의가 그대로다.

Django 의 `db_collation` 은 이름이 백엔드마다 달라 한 모델 정의로 쓸 수 없다(6.1 도 같다).
그래서 collation 을 연결의 DB 종류가 정한다. `db_collation` 을 직접 주면 그 값이 이긴다.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from django.db import models
from django.db.backends.base.base import BaseDatabaseWrapper

# NO PAD 이진 비교 — 끝 공백도 다르다고 본다(8.0.17+). `utf8mb4_bin` 은 PAD SPACE 라 `a` = `a␠`.
MYSQL_EXACT = "utf8mb4_0900_bin"
# MariaDB·MySQL 8.0.17 미만에는 NO PAD 이진이 없다.
MYSQL_EXACT_FALLBACK = "utf8mb4_bin"


def mysql_exact_collation(connection: BaseDatabaseWrapper) -> str:
    mariadb = connection.mysql_is_mariadb  # type: ignore[attr-defined]
    if mariadb or connection.mysql_version < (8, 0, 17):  # type: ignore[attr-defined]
        return MYSQL_EXACT_FALLBACK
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
