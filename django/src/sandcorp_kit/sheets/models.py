"""`ImportJob` — 엑셀 가져오기 한 건(spec/modules/sheets.md 「ImportJob」)."""

from __future__ import annotations

from django.db import models

from sandcorp_kit.core.clock import now
from sandcorp_kit.core.ids import new_ulid
from sandcorp_kit.core.models import TenantScoped


class ImportJob(TenantScoped):
    """올린 파일(원본 바이트 — storage 모듈 전까지 DB 에 둔다)과 미리보기·확정 결과.

    상태 전이(spec 「상태 전이」): uploaded → validated(미리보기) → committing(확정 중, 임대)
    → committed. committing 에서 재검증 거부·임대 만료 → validated, 예기치 않은 오류 → failed.
    uploaded·validated 가 보관 기간을 넘기면 expired.
    """

    class Status(models.TextChoices):
        UPLOADED = "uploaded"
        VALIDATED = "validated"
        COMMITTING = "committing"
        COMMITTED = "committed"
        FAILED = "failed"
        EXPIRED = "expired"

    id = models.CharField(primary_key=True, max_length=26, default=new_ulid, editable=False)
    spec_key = models.CharField(max_length=100)
    file_name = models.CharField(max_length=255, blank=True, default="")
    file_hash = models.CharField(max_length=64)
    content = models.BinaryField(default=b"")
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.UPLOADED)
    commit_mode = models.CharField(max_length=16, blank=True, default="")
    total = models.PositiveIntegerField(default=0)
    valid = models.PositiveIntegerField(default=0)
    invalid = models.PositiveIntegerField(default=0)
    errors = models.JSONField(default=list, blank=True)
    # 올린 사람 — 내부 사용자 id, 없으면 `iss sub`.
    created_by = models.CharField(max_length=300)
    created_at = models.DateTimeField(default=now)
    locked_until = models.DateTimeField(null=True, blank=True)
    # 확정 주인 표지 — 잡을 때마다 1 올린다. 끝 쓰기·되돌림은 이 값과 마감을 함께 본다(E3 #82).
    claims = models.PositiveIntegerField(default=0, db_default=0)
    committed_at = models.DateTimeField(null=True, blank=True)
    # 확정된 작업만 file_hash 를 여기 둔다 — (테넌트, 파일 해시) 재확정 금지(NULL 은 겹쳐도 됨).
    committed_hash = models.CharField(max_length=64, null=True, blank=True)  # noqa: DJ001 — NULL 은 유일 제약에서 겹쳐도 된다
    purged_at = models.DateTimeField(null=True, blank=True)
    error = models.TextField(blank=True, default="")

    class Meta:
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(
                fields=["tenant", "committed_hash"], name="kit_sheets_import_once"
            )
        ]
        indexes = [  # noqa: RUF012 — Django Meta
            models.Index(fields=["created_at"], name="kit_sheets_import_created"),
        ]

    def __str__(self) -> str:
        return f"{self.spec_key}:{self.pk}"
