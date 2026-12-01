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


class Proposal(TenantScoped):
    """승인 큐의 제안 한 건(spec/modules/ai.md 「승인 큐」). 상태는 조건부 갱신으로만 바꾼다.

    pending → approved → executing → executed | failed. pending → rejected·expired.
    `rule` FK 는 `Rule` 과 함께 K20 이 더한다(origin=rule 은 그때부터).
    """

    class Status(models.TextChoices):
        PENDING = "pending"
        APPROVED = "approved"
        REJECTED = "rejected"
        EXECUTING = "executing"
        EXECUTED = "executed"
        FAILED = "failed"
        EXPIRED = "expired"

    class Origin(models.TextChoices):
        RULE = "rule"
        MCP = "mcp"
        MANUAL = "manual"

    class Via(models.TextChoices):
        WEB = "web"
        API = "api"
        MCP = "mcp"

    class DecisionKind(models.TextChoices):
        HUMAN = "human"
        AUTO = "auto"

    id = models.CharField(primary_key=True, max_length=26, default=new_ulid, editable=False)
    action_key = models.CharField(max_length=100)
    # 대상 행 — `app_label.model` 과 pk. 대상 없는 동작이면 빈 값.
    target_type = models.CharField(max_length=100, blank=True, default="")
    target_id = models.CharField(max_length=64, blank=True, default="")
    # 만들 때 대상의 판(`actions.version_of`). 실행 직전 다르면 target_changed.
    target_version = models.CharField(max_length=64, blank=True, default="")
    payload = models.JSONField(default=dict)
    draft_text = models.TextField(blank=True, default="")
    reason = models.TextField(blank=True, default="")
    ai_run = models.ForeignKey(
        AiRun, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    origin = models.CharField(max_length=8, choices=Origin.choices)
    # 사람 요청자 user_id(규칙발이면 빈 값). 자기 승인 판정은 이것으로.
    requested_by_user = models.CharField(max_length=64, blank=True, default="")
    requested_via = models.CharField(max_length=8, choices=Via.choices, blank=True, default="")
    # 요청 당시 위임 상한(토큰 스코프 ∩ 역할). 실행 때 요청자의 그때 역할과 다시 교집합.
    requested_scopes = models.JSONField(default=list)
    rule_owner_user = models.CharField(max_length=64, blank=True, default="")
    decision_kind = models.CharField(
        max_length=8, choices=DecisionKind.choices, blank=True, default=""
    )
    # 실행 주체 표시(`ai:proposal:<id>`).
    executor_principal = models.CharField(max_length=100, blank=True, default="")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    version = models.PositiveIntegerField(default=1)
    decided_by_user = models.CharField(max_length=64, blank=True, default="")
    decided_at = models.DateTimeField(null=True, blank=True)
    decision_note = models.TextField(blank=True, default="")
    edited = models.BooleanField(default=False)
    expires_at = models.DateTimeField()
    # 멱등 키 = id. `Action.execute` 에 넘긴다.
    execution_key = models.CharField(max_length=26, blank=True, default="")
    # 실행 임대 — 이 시각까지 `executing` 을 잡은 워커가 있다. 지나면 다른 워커가 같은 키로 다시.
    lease_until = models.DateTimeField(null=True, blank=True)
    attempts = models.PositiveSmallIntegerField(default=0)
    result = models.JSONField(null=True, blank=True)
    # failed 의 까닭: forbidden·approver_revoked·origin_inactive·target_changed·error 코드.
    failure = models.CharField(max_length=64, blank=True, default="")
    created_at = models.DateTimeField(default=now)
    executed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [  # noqa: RUF012 — Django Meta
            models.Index(fields=["tenant", "status", "created_at"], name="kit_ai_proposal_status"),
            models.Index(fields=["status", "lease_until"], name="kit_ai_proposal_lease"),
        ]

    def __str__(self) -> str:
        return f"{self.action_key}:{self.pk}:{self.status}"
