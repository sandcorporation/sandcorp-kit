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


class KeyRecord(models.Model):
    """운영 키 묶음에서 뺀 키의 기록(키 재료는 담지 않는다 — spec/modules/privacy.md 「암호화」).

    `retired_at` — `kit_privacy retire` 가 옛 키로 된 값 0 을 확인하고 운영 묶음에서 뺀 시각.
    `destroyed_at` — `kit_privacy destroy` 가 백업 보관 기간이 지난 것을 확인하고 폐기한 시각.
    """

    kid = models.CharField(primary_key=True, max_length=32)
    retired_at = models.DateTimeField(null=True, blank=True)
    destroyed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "kit_privacy_key_record"

    def __str__(self) -> str:
        return self.kid


class RotationRun(models.Model):
    """재암호화(`kit_privacy rotate`) 진행률 — 끝난 뒤에도 남는다."""

    class Status(models.TextChoices):
        RUNNING = "running", "진행 중"
        DONE = "done", "끝"
        FAILED = "failed", "실패"

    id = models.CharField(primary_key=True, max_length=26, default=new_ulid, editable=False)
    target_kid = models.CharField(max_length=32)
    started_at = models.DateTimeField(default=now)
    finished_at = models.DateTimeField(null=True, blank=True)
    total = models.PositiveBigIntegerField(default=0)
    done = models.PositiveBigIntegerField(default=0)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.RUNNING)

    class Meta:
        db_table = "kit_privacy_rotation_run"

    def __str__(self) -> str:
        return f"{self.target_kid} {self.done}/{self.total}"


class PurgeWatermark(models.Model):
    """DB 가 알고 있는 파기 원장의 끝(`entry_id`). 원장이 이보다 더 나가 있으면 백업 복원으로
    DB 가 뒤로 간 것이다 → 재적용 전까지 `/readyz` 503."""

    name = models.CharField(primary_key=True, max_length=32)
    entry_id = models.CharField(max_length=40, blank=True, default="")
    at = models.DateTimeField(default=now)

    class Meta:
        db_table = "kit_privacy_purge_watermark"

    def __str__(self) -> str:
        return f"{self.name}@{self.entry_id}"


class PendingFile(models.Model):
    """파기 트랜잭션은 커밋됐는데 아직 못 지운 저장소 파일. 지우면 행도 지운다.

    행이 하나라도 남아 있으면 파기가 끝나지 않은 것이다(`replay_state` 가 `files_pending`) —
    다음 파기 실행(`run_policy`)이 먼저 다시 지운다. 테넌트 열은 문맥 없이 읽는 점검용 값이다."""

    key = models.CharField(primary_key=True, max_length=200)
    tenant_id = models.CharField(max_length=26)
    since = models.DateTimeField(default=now)

    class Meta:
        db_table = "kit_privacy_pending_file"

    def __str__(self) -> str:
        return self.key


class PurgedSubject(TenantScoped):
    """파기한 정보주체 행 — 익명화·보관 행이 정책에 다시 걸리지 않게 한다(원문 없음)."""

    model_label = models.CharField(max_length=100)
    object_id = models.CharField(max_length=64)
    policy = models.CharField(max_length=100)
    action = models.CharField(max_length=16)
    at = models.DateTimeField(default=now)

    class Meta:
        db_table = "kit_privacy_purged_subject"
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(
                fields=["tenant", "model_label", "object_id"], name="kit_privacy_purged_once"
            )
        ]


class PurgeLog(TenantScoped):
    """보관 정책 실행 요약(정책·건수·시각) — 원장과 달리 DB 안의 요약이다."""

    id = models.CharField(primary_key=True, max_length=26, default=new_ulid, editable=False)
    policy = models.CharField(max_length=100)
    model_label = models.CharField(max_length=100)
    action = models.CharField(max_length=16)
    count = models.PositiveIntegerField(default=0)
    at = models.DateTimeField(default=now)
    replay = models.BooleanField(default=False, db_default=False)

    class Meta:
        db_table = "kit_privacy_purge_log"
        indexes = [  # noqa: RUF012 — Django Meta
            models.Index(fields=["tenant", "at"], name="kit_privacy_purgelog_at")
        ]


class HeldRecord(TenantScoped):
    """법정 보관으로 파기에서 분리한 행(`legal_hold`). `hold_until` 이 지나면 기간 끝 파기."""

    id = models.CharField(primary_key=True, max_length=26, default=new_ulid, editable=False)
    policy = models.CharField(max_length=100)
    model_label = models.CharField(max_length=100)
    object_id = models.CharField(max_length=64)
    basis = models.CharField(max_length=200)
    hold_until = models.DateTimeField()
    created_at = models.DateTimeField(default=now)

    class Meta:
        db_table = "kit_privacy_held_record"
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(
                fields=["tenant", "model_label", "object_id"], name="kit_privacy_held_once"
            )
        ]
        indexes = [  # noqa: RUF012 — Django Meta
            models.Index(fields=["tenant", "hold_until"], name="kit_privacy_held_until")
        ]
