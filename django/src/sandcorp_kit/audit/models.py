"""`AuditEvent`(업무 변경·보안 기록 한 표)·`AuditChainHead`(spec/modules/audit.md)."""

from django.db import models

from sandcorp_kit.core.ids import new_ulid
from sandcorp_kit.core.models import Tenant


class AuditEvent(models.Model):
    """추가만 한다. 수정·삭제 API 가 없다."""

    class Kind(models.TextChoices):
        CHANGE = "change"
        SECURITY = "security"

    class Result(models.TextChoices):
        OK = "ok"
        DENIED = "denied"
        ERROR = "error"

    id = models.CharField(primary_key=True, max_length=26, default=new_ulid, editable=False)
    kind = models.CharField(max_length=16, choices=Kind.choices)
    # 보안 기록은 업무 트랜잭션 밖의 연결로 쓴다 — 아직 커밋되지 않은 테넌트를 가리킬 수 있어
    # DB 제약을 걸지 않는다. 테넌트를 정하기 전의 거부(`tenant_mismatch`)는 null.
    tenant = models.ForeignKey(
        Tenant,
        null=True,
        on_delete=models.DO_NOTHING,
        db_constraint=False,
        related_name="+",
    )
    at = models.DateTimeField()
    actor_sub = models.CharField(max_length=255, blank=True, default="")
    actor_kind = models.CharField(max_length=16, blank=True, default="")
    actor_display = models.CharField(max_length=255, blank=True, default="")
    via = models.CharField(max_length=16, blank=True, default="")
    action = models.CharField(max_length=100)
    target_type = models.CharField(max_length=100, blank=True, default="")
    target_id = models.CharField(max_length=64, blank=True, default="")
    changes = models.JSONField(default=dict, blank=True)
    meta = models.JSONField(default=dict, blank=True)
    request_id = models.CharField(max_length=64, blank=True, default="")
    ip = models.CharField(max_length=45, blank=True, default="")
    result = models.CharField(max_length=16, choices=Result.choices, default=Result.OK)
    # `HASH_CHAIN` 이 켜져 있을 때만 채운다. 사슬은 `<kind>:<tenant_id 또는 ->` 마다 하나.
    chain = models.CharField(max_length=48, blank=True, default="")
    chain_seq = models.PositiveBigIntegerField(null=True)
    prev_hash = models.CharField(max_length=64, blank=True, default="")
    row_hash = models.CharField(max_length=64, blank=True, default="")

    class Meta:
        db_table = "kit_audit_event"
        indexes = [  # noqa: RUF012 — Django Meta
            models.Index(fields=["tenant", "target_type", "target_id"], name="kit_audit_target"),
            models.Index(fields=["tenant", "at"], name="kit_audit_at"),
        ]
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(fields=["chain", "chain_seq"], name="kit_audit_chain_seq")
        ]

    def __str__(self) -> str:
        return f"{self.at:%Y-%m-%d %H:%M:%S} {self.action} {self.result}"


class AuditChainHead(models.Model):
    """사슬마다 마지막 행. 잠가서 사슬에 붙이는 쓰기를 한 줄로 세운다."""

    chain = models.CharField(primary_key=True, max_length=48)
    last_seq = models.PositiveBigIntegerField()
    last_hash = models.CharField(max_length=64)

    class Meta:
        db_table = "kit_audit_chain_head"

    def __str__(self) -> str:
        return f"{self.chain}#{self.last_seq}"
