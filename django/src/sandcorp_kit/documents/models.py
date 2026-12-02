"""`Document`(spec/modules/documents.md 「모델」).

상태 칸(`Document.status`)은 `service` 의 전이표로만 쓴다(조건부 UPDATE). 번호는 테넌트·종류·
연도별 연번이고 `(tenant, type, number)`·`(tenant, type, year, seq)` 가 유일하다 — 발행은 테넌트 행
잠금 아래서 다음 번호를 정한다(`service._allocate`).
"""

from __future__ import annotations

from typing import ClassVar

from django.db import models

from sandcorp_kit.core.fields import FieldRule, FieldRules
from sandcorp_kit.core.ids import new_ulid
from sandcorp_kit.core.models import TenantScoped
from sandcorp_kit.storage.models import StoredFile


class Document(TenantScoped):
    """발행한 문서 하나. `data` 는 발행 때 스냅숏이라 원본이 바뀌어도 같은 판이 다시 그려진다.

    `draft` 는 번호를 받았고 아직 PDF 가 없다(렌더링 실패·진행 중). `issued` 는 PDF(`file`)와 해시
    (`sha256`)가 있다. `void` 는 무효 — 번호는 남고 다시 쓰이지 않는다."""

    class Status(models.TextChoices):
        DRAFT = "draft"
        ISSUED = "issued"
        VOID = "void"

    id = models.CharField(primary_key=True, max_length=26, default=new_ulid, editable=False)
    type = models.CharField(max_length=32)
    key = models.CharField(max_length=191)
    year = models.PositiveSmallIntegerField()
    seq = models.PositiveIntegerField()
    number = models.CharField(max_length=40)
    ref = models.CharField(max_length=191, blank=True, default="")
    template_version = models.PositiveIntegerField()
    data = models.JSONField(default=dict)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.DRAFT)
    file = models.ForeignKey(
        StoredFile, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    sha256 = models.CharField(max_length=64, blank=True, default="")
    pages = models.PositiveIntegerField(default=0)
    render_attempts = models.PositiveIntegerField(default=0)
    render_error = models.CharField(max_length=32, blank=True, default="")
    created_by = models.CharField(max_length=191)
    created_at = models.DateTimeField()
    issued_at = models.DateTimeField(null=True, blank=True)
    void_at = models.DateTimeField(null=True, blank=True)
    void_reason = models.CharField(max_length=200, blank=True, default="")

    # 데이터 스냅숏에는 금액·이름·연락처가 들어갈 수 있다 — 기록·내보내기에서 가린다.
    kit_fields: ClassVar[FieldRules] = {"data": FieldRule(secret=True)}
    kit_display: ClassVar[str] = "number"

    class Meta:
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(fields=["tenant", "key"], name="kit_documents_key"),
            models.UniqueConstraint(
                fields=["tenant", "type", "number"], name="kit_documents_number"
            ),
            models.UniqueConstraint(
                fields=["tenant", "type", "year", "seq"], name="kit_documents_seq"
            ),
        ]
        indexes = [  # noqa: RUF012 — Django Meta
            models.Index(fields=["tenant", "status", "created_at"], name="kit_documents_status"),
            models.Index(fields=["tenant", "type", "ref"], name="kit_documents_ref"),
        ]

    def __str__(self) -> str:
        return self.number
