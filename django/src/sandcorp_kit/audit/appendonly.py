"""추가만 하는 표(감사 기록·접속기록)가 함께 쓰는 막음 — 저장한 행은 고치거나 지울 수 없다.

지우는 길은 모듈마다의 보관 기간 파기뿐이고, 그 파기는 `audit.chain.trim_front` 를 지난다.
"""

from __future__ import annotations

from typing import Any, ClassVar

from django.db import models


class AppendOnlyQuerySet[M: models.Model](models.QuerySet[M]):
    error: ClassVar[type[RuntimeError]]
    subject: ClassVar[str]  # 오류 문장의 주어(조사까지)

    def update(self, **kwargs: Any) -> int:  # Any: QuerySet.update 서명 그대로
        raise self.error(f"{self.subject} 고칠 수 없다")

    def delete(self) -> tuple[int, dict[str, int]]:
        raise self.error(f"{self.subject} 지울 수 없다")

    def bulk_update(
        self, objs: Any, fields: Any, batch_size: int | None = None
    ) -> int:  # Any: 서명
        raise self.error(f"{self.subject} 고칠 수 없다")

    def update_or_create(self, *args: Any, **kwargs: Any) -> tuple[M, bool]:  # Any: 서명
        raise self.error(f"{self.subject} 고칠 수 없다")


class AppendOnlyModel(models.Model):
    error: ClassVar[type[RuntimeError]]
    subject: ClassVar[str]

    class Meta:
        abstract = True

    def save(self, *args: Any, **kwargs: Any) -> None:  # Any: Model.save 서명 그대로
        if not self._state.adding:
            raise self.error(f"{self.subject} 다시 저장할 수 없다")
        kwargs["force_insert"] = True
        super().save(*args, **kwargs)

    def delete(self, *args: Any, **kwargs: Any) -> tuple[int, dict[str, int]]:  # Any: 서명
        raise self.error(f"{self.subject} 지울 수 없다")
