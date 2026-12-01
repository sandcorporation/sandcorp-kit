"""`StoredFile`(spec/modules/storage.md 「StoredFile」)."""

from __future__ import annotations

from typing import ClassVar

from django.db import models

from sandcorp_kit.core.fields import FieldRule, FieldRules
from sandcorp_kit.core.ids import new_ulid
from sandcorp_kit.core.models import TenantScoped


class StoredFile(TenantScoped):
    """저장소 객체 하나. 바이트는 어댑터에, 이 행은 메타데이터·상태만.

    `key` 는 불변 키 `<tenant>/<purpose>/<ULID>` — ready 뒤 덮어쓸 길이 없다(PUT 서명은 임시 키
    `incoming_key` 에만 낸다). `adapter`·`account_id` 는 바이트를 둔 어댑터·계정(M0.1 기록 조회).
    """

    class Status(models.TextChoices):
        PENDING = "pending"
        READY = "ready"
        DELETED = "deleted"

    id = models.CharField(primary_key=True, max_length=26, default=new_ulid, editable=False)
    key = models.CharField(max_length=200, unique=True)
    incoming_key = models.CharField(max_length=200)
    name = models.CharField(max_length=255)
    size = models.BigIntegerField()
    content_type = models.CharField(max_length=100)
    sha256 = models.CharField(max_length=64)
    owner = models.CharField(max_length=191)
    purpose = models.CharField(max_length=64)
    related = models.CharField(max_length=191, blank=True, default="")
    retain_until = models.DateTimeField(null=True, blank=True)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING)
    adapter = models.CharField(max_length=64)
    account_id = models.CharField(max_length=191)
    created_at = models.DateTimeField()
    ready_at = models.DateTimeField(null=True, blank=True)
    deleted_at = models.DateTimeField(null=True, blank=True)

    kit_fields: ClassVar[FieldRules] = {
        "key": FieldRule(secret=True),
        "incoming_key": FieldRule(secret=True),
    }
    kit_display: ClassVar[str] = "name"

    class Meta:
        indexes = [  # noqa: RUF012 — Django Meta
            models.Index(fields=["tenant", "status", "created_at"], name="kit_storage_file_status"),
        ]

    def __str__(self) -> str:
        return self.name
