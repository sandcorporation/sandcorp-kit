"""`JobRun` — 예약 작업 실행 한 회차(spec/modules/jobs.md 「JobRun」)."""

from __future__ import annotations

from django.db import models

from sandcorp_kit.core.models import Tenant

# 부모(테넌트 작업의 회차)·global 실행의 `run_slot`. 하위 실행은 `t:<tenant_id>`.
WHOLE = "*"


def tenant_slot(tenant_id: str) -> str:
    return f"t:{tenant_id}"


class JobRun(models.Model):
    """워커만 쓴다. 테넌트로 갈리지만 `TenantScoped` 가 아니다 — 워커가 모든 테넌트의 회차를 집는다.

    유일 제약은 조건 없는 `(key, run_slot, scheduled_for)` 하나. `run_slot` 에 NULL 이 없으므로
    부모·global·하위가 모두 같은 제약으로 막힌다(MySQL 에서도 성립).
    """

    class Status(models.TextChoices):
        PENDING = "pending"
        RUNNING = "running"
        OK = "ok"
        FAILED = "failed"
        TIMEOUT = "timeout"
        SKIPPED = "skipped"

    key = models.CharField(max_length=100)
    tenant = models.ForeignKey(
        Tenant, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    run_slot = models.CharField(max_length=40)
    parent = models.ForeignKey(
        "self", on_delete=models.CASCADE, null=True, blank=True, related_name="children"
    )
    scheduled_for = models.DateTimeField()
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING)
    attempts = models.PositiveIntegerField(default=0)
    locked_until = models.DateTimeField(null=True, blank=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    error = models.TextField(blank=True, default="")
    output = models.TextField(blank=True, default="")

    class Meta:
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(
                fields=["key", "run_slot", "scheduled_for"], name="kit_jobs_run_slot"
            )
        ]
        indexes = [  # noqa: RUF012 — Django Meta
            models.Index(fields=["status", "locked_until"], name="kit_jobs_run_due"),
        ]

    def __str__(self) -> str:
        return f"{self.key}@{self.run_slot}:{self.scheduled_for.isoformat()}"

    @property
    def done(self) -> bool:
        return self.status not in (self.Status.PENDING, self.Status.RUNNING)
