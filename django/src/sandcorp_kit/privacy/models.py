"""`AccessLog`(개인정보처리시스템 접속기록)·`AccessChainHead`(spec/modules/privacy.md 「접속기록」).

접속기록은 감사와 별도 표이고 **추가만** 한다 — 수정·삭제 API 가 없다. 저장된 행을 다시
저장하거나 지우면 `AccessLogImmutable`, 질의 집합의 `update`·`delete`·`bulk_update` 도 같다.
보관 기간이 지난 행만 `access.purge_expired` 가 지운다(앞쪽부터, 사슬 닻을 옮기며).
개인정보 원문은 어떤 열에도 넣지 않는다 — 대상은 내부 기본 키로만 가리킨다.
"""

from __future__ import annotations

from typing import Any, ClassVar

from django.db import models

from sandcorp_kit.audit.chain import GENESIS
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.ids import new_ulid
from sandcorp_kit.core.models import TenantManager, TenantScoped


class AccessLogImmutable(RuntimeError):
    """접속기록 행을 고치거나 지우려 했다(코드 오류 — HTTP 로 나가지 않는다)."""


class AccessLogQuerySet(models.QuerySet["AccessLog"]):
    def update(self, **kwargs: Any) -> int:  # Any: QuerySet.update 서명 그대로
        raise AccessLogImmutable("접속기록은 고칠 수 없다")

    def delete(self) -> tuple[int, dict[str, int]]:
        raise AccessLogImmutable("접속기록은 지울 수 없다")

    def bulk_update(
        self, objs: Any, fields: Any, batch_size: int | None = None
    ) -> int:  # Any: 서명
        raise AccessLogImmutable("접속기록은 고칠 수 없다")

    def update_or_create(self, *args: Any, **kwargs: Any) -> tuple[AccessLog, bool]:  # Any: 서명
        raise AccessLogImmutable("접속기록은 고칠 수 없다")


class AccessLogManager(TenantManager["AccessLog"]):
    def get_queryset(self) -> models.QuerySet[AccessLog]:
        base = super().get_queryset()
        return AccessLogQuerySet(model=base.model, query=base.query, using=base.db)


class AccessLog(TenantScoped):
    class Action(models.TextChoices):
        VIEW = "view", "조회"
        REVEAL = "reveal", "원문 열람"
        UPDATE = "update", "수정"
        DELETE = "delete", "삭제"
        DOWNLOAD = "download", "다운로드"
        IMPORT = "import", "가져오기"
        EXPORT = "export", "내보내기"

    id = models.CharField(primary_key=True, max_length=26, default=new_ulid, editable=False)
    at = models.DateTimeField(default=now)
    # 계정 — 내부 사용자 id(없으면 `iss sub`)와 표시 이름.
    user_id = models.CharField(max_length=255, blank=True, default="")
    actor_kind = models.CharField(max_length=16, blank=True, default="")
    actor_display = models.CharField(max_length=255, blank=True, default="")
    ip = models.CharField(max_length=45, blank=True, default="")
    action = models.CharField(max_length=16, choices=Action.choices)
    # 처리한 정보주체 식별 정보 — 모델 이름과 내부 기본 키(목록·내보내기는 빈 값 + `count`).
    target_type = models.CharField(max_length=100, blank=True, default="")
    target_id = models.CharField(max_length=64, blank=True, default="")
    count = models.PositiveIntegerField(default=1, db_default=1)
    # 다운로드·내보내기·원문 열람의 사유. 사유에 개인정보를 적지 않게 안내한다(화면 몫).
    reason = models.CharField(max_length=500, blank=True, default="")
    # 다룬 필드 이름 등(원문 없음).
    detail = models.JSONField(default=dict, blank=True)
    request_id = models.CharField(max_length=64, blank=True, default="")
    # 해시 사슬 — 테넌트마다 하나. 항상 켜져 있다(감사의 `HASH_CHAIN` 설정과 무관).
    chain_seq = models.PositiveBigIntegerField()
    prev_hash = models.CharField(max_length=64)
    row_hash = models.CharField(max_length=64)

    objects: ClassVar[AccessLogManager] = AccessLogManager()

    class Meta:
        db_table = "kit_privacy_access_log"
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(fields=["tenant", "chain_seq"], name="kit_privacy_access_seq")
        ]
        indexes = [  # noqa: RUF012 — Django Meta
            models.Index(fields=["tenant", "at"], name="kit_privacy_access_at"),
            models.Index(fields=["tenant", "target_type", "target_id"], name="kit_privacy_target"),
        ]

    def __str__(self) -> str:
        return f"{self.at:%Y-%m-%d %H:%M:%S} {self.action} {self.target_type}"

    def __repr__(self) -> str:
        # 사유·상세는 싣지 않는다 — 로그·오류 본문에 나가도 개인정보가 없다.
        return f"<AccessLog {self.pk} {self.action} {self.target_type}:{self.target_id}>"

    def save(self, *args: Any, **kwargs: Any) -> None:  # Any: Model.save 서명 그대로
        if not self._state.adding:
            raise AccessLogImmutable("접속기록은 다시 저장할 수 없다")
        kwargs["force_insert"] = True
        super().save(*args, **kwargs)

    def delete(self, *args: Any, **kwargs: Any) -> tuple[int, dict[str, int]]:  # Any: 서명
        raise AccessLogImmutable("접속기록은 지울 수 없다")


class AccessChainHead(models.Model):
    """테넌트마다 사슬의 마지막 행. 잠가서 붙이는 쓰기를 한 줄로 세운다.

    `anchor_*` 는 보관 기간 파기가 앞쪽을 지운 자리 — 검증은 닻부터 시작한다.
    """

    chain = models.CharField(primary_key=True, max_length=64)
    last_seq = models.PositiveBigIntegerField()
    last_hash = models.CharField(max_length=64)
    anchor_seq = models.PositiveBigIntegerField(default=0, db_default=0)
    anchor_hash = models.CharField(max_length=64, default=GENESIS, db_default=GENESIS)

    class Meta:
        db_table = "kit_privacy_access_head"

    def __str__(self) -> str:
        return f"{self.chain}#{self.last_seq}"
