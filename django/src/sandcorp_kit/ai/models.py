"""`PromptVersion`·`AiRun`·`AiBudget`(spec/modules/ai.md)."""

from __future__ import annotations

from decimal import Decimal

from django.db import models

from sandcorp_kit.core.clock import now
from sandcorp_kit.core.ids import new_ulid
from sandcorp_kit.core.models import TenantScoped


class PromptVersion(models.Model):
    """프롬프트 한 판. 판은 고치지 않고 새로 더한다(`prompts.publish`). 키마다 `active` 는 하나.

    키트 공용(테넌트로 갈리지 않는다) — 프롬프트는 코드와 함께 배포되는 설정이다.
    """

    key = models.CharField(max_length=100)
    version = models.PositiveIntegerField()
    system = models.TextField(blank=True, default="")
    # 변수는 `{{ 이름 }}`. 값은 다시 해석하지 않는다.
    template = models.TextField()
    # `max_tokens`·`temperature`.
    params = models.JSONField(default=dict, blank=True)
    output_schema = models.JSONField(null=True, blank=True)
    active = models.BooleanField(default=False)
    created_by = models.CharField(max_length=300, blank=True, default="")
    created_at = models.DateTimeField(default=now)

    class Meta:
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(fields=["key", "version"], name="kit_ai_prompt_version")
        ]

    def __str__(self) -> str:
        return f"{self.key}@{self.version}"


class AiBudget(TenantScoped):
    """테넌트의 달(`YYYY-MM`, 설정 시간대 달력)별 비용. 예약은 이 행을 잠그고 더한다."""

    month = models.CharField(max_length=7)
    spent = models.DecimalField(max_digits=14, decimal_places=4, default=Decimal(0))
    reserved = models.DecimalField(max_digits=14, decimal_places=4, default=Decimal(0))

    class Meta:
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(fields=["tenant", "month"], name="kit_ai_budget_month")
        ]

    def __str__(self) -> str:
        return f"{self.month}: {self.spent}+{self.reserved}"


class AiRun(TenantScoped):
    """LLM 호출 한 번. 대체 모델로 넘어가면 새 행(`fallback_from`)이다.

    상태: pending(예약됨·호출 중) → ok·refused·error. 예약 전에 한도에 걸리면 budget_exceeded.
    `settled_at` 이 채워지면 예약(`reserved_krw`)을 풀고 `cost_krw` 를
    `month` 의 spent 에 더한 것이다.
    """

    class Status(models.TextChoices):
        PENDING = "pending"
        OK = "ok"
        ERROR = "error"
        REFUSED = "refused"
        BUDGET_EXCEEDED = "budget_exceeded"

    id = models.CharField(primary_key=True, max_length=26, default=new_ulid, editable=False)
    purpose = models.CharField(max_length=100)
    prompt_version = models.ForeignKey(
        PromptVersion, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    provider = models.CharField(max_length=32)
    model = models.CharField(max_length=100)
    # 대상(예: `booking:01J…`·`dashboard:2026-12-01`).
    input_ref = models.CharField(max_length=200, blank=True, default="")
    input_digest = models.CharField(max_length=64)
    # 입력 원문 — `AI.STORE_INPUT` 이 참일 때만(기본은 해시만).
    input_text = models.TextField(blank=True, default="")
    output = models.JSONField(null=True, blank=True)
    usage = models.JSONField(default=dict, blank=True)
    cost_krw = models.DecimalField(max_digits=14, decimal_places=4, default=Decimal(0))
    reserved_krw = models.DecimalField(max_digits=14, decimal_places=4, default=Decimal(0))
    month = models.CharField(max_length=7)
    latency_ms = models.PositiveIntegerField(default=0)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING)
    error = models.TextField(blank=True, default="")
    # 부른 주체 — 내부 사용자 id, 없으면 `iss sub`. `principal_kind` 는 user·client·ai·system·job.
    principal = models.CharField(max_length=300)
    principal_kind = models.CharField(max_length=16)
    fallback_from = models.ForeignKey(
        "self", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    created_at = models.DateTimeField(default=now)
    settled_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [  # noqa: RUF012 — Django Meta
            models.Index(fields=["tenant", "created_at"], name="kit_ai_run_created"),
            models.Index(fields=["settled_at", "created_at"], name="kit_ai_run_unsettled"),
        ]

    def __str__(self) -> str:
        return f"{self.purpose}:{self.pk}:{self.status}"
