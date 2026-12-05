"""`PromptVersion`·`AiRun`·`AiBudget`·`Proposal`·`Rule`·`RuleRun`·`AiAuthored`(spec/modules/ai.md)."""

from __future__ import annotations

from decimal import Decimal
from typing import TYPE_CHECKING

from django.db import models

from sandcorp_kit.core.clock import now
from sandcorp_kit.core.ids import new_ulid
from sandcorp_kit.core.models import TenantScoped

if TYPE_CHECKING:
    from sandcorp_kit.usage.errors import UsageLimitExceeded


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
    """**옛 표 — 더는 쓰지 않는다**(월 예산은 `kit_usage` 의 규칙 `ai.monthly.cost` 가 센다).

    원화 값이 남은 채 데이터 이전(U06 `kit_usage.*_from_ai`)을 기다린다 — 이전과 `kit_ai.0007` 이
    표를 지운다. 그때까지 코드는 읽지도 쓰지도 않는다.
    """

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
    `settled_at` 이 채워지면 사용량 예약(`usage_reservation`)을 정산했고 실제 비용이 `cost_usd` 다.
    """

    # 한도 거부 때 부른 쪽에 넘기는 값(저장하지 않는다 — `raise_for` 가 `Retry-After` 를 만든다).
    limit_error: UsageLimitExceeded | None = None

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
    # 옛 원화 칸 — 쓰지 않는다(이전 뒤 `kit_ai.0007` 이 지운다).
    cost_krw = models.DecimalField(max_digits=14, decimal_places=4, default=Decimal(0))
    reserved_krw = models.DecimalField(max_digits=14, decimal_places=4, default=Decimal(0))
    # 실제(또는 예약액으로 확정한) 비용 — USD, 소수 6자리. 원화는 표시 때만 곱한다.
    # `db_default` — 롤링 배포 중 옛 코드가 이 열을 모르고 INSERT 해도 깨지지 않는다.
    cost_usd = models.DecimalField(
        max_digits=14, decimal_places=6, default=Decimal(0), db_default=Decimal(0)
    )
    # 호출 앞에 잡은 사용량 예약(M17) — 한도 거부 행은 예약이 없다.
    usage_reservation = models.ForeignKey(
        "kit_usage.UsageReservation",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
    )
    # 예약한 달(`YYYY-MM`, `USAGE["TZ"]`) — 보고용.
    month = models.CharField(max_length=7)
    latency_ms = models.PositiveIntegerField(default=0)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING)
    error = models.TextField(blank=True, default="")
    # 기계가 읽는 오류 갈래 — `provider_uncertain`(보낸 뒤 응답을 잃음, C10). 그 밖은 빈 값.
    # 한도 거부는 `usage_limit:<규칙 key>`.
    error_code = models.CharField(max_length=120, blank=True, default="")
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


# 임대 마감 열 이름 — `core.lease` 의 `field`(다른 일거리 모델은 `locked_until`).
LEASE_FIELD = "lease_until"


class Proposal(TenantScoped):
    """승인 큐의 제안 한 건(spec/modules/ai.md 「승인 큐」). 상태는 조건부 갱신으로만 바꾼다.

    pending → approved → executing → executed | failed. pending → rejected·expired.
    규칙발(origin=rule)은 `rule` 이 있고, auto 자격이면 approved·decision_kind=auto 로 태어난다.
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
    rule = models.ForeignKey(
        "kit_ai.Rule", on_delete=models.PROTECT, null=True, blank=True, related_name="proposals"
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


class Rule(TenantScoped):
    """자동화 규칙(spec/modules/ai.md 「자동화 규칙」). 트리거(이벤트 이름) → 조건 → AI 실행 → 제안.

    주기 트리거는 `kit_jobs` 작업이 이벤트를 쏜다(`rules.fire`). 스코프는 owner 의 스코프를 넘지
    못한다(저장 때 거부, 실행 때 owner 의 그때 스코프와 다시 교집합).
    """

    class Mode(models.TextChoices):
        AUTO = "auto"
        APPROVE = "approve"

    name = models.CharField(max_length=200)
    trigger = models.CharField(max_length=100)
    # [{"field": "status", "op": "eq", "value": "requested"}, ...] — 모두 참이어야 한다.
    condition = models.JSONField(default=list, blank=True)
    purpose = models.CharField(max_length=100)
    # 프롬프트 키(빈 값이면 용도 이름).
    prompt_key = models.CharField(max_length=100, blank=True, default="")
    action_key = models.CharField(max_length=100)
    mode = models.CharField(max_length=8, choices=Mode.choices, default=Mode.APPROVE)
    scopes = models.JSONField(default=list)
    enabled = models.BooleanField(default=True)
    owner = models.CharField(max_length=64)
    version = models.PositiveIntegerField(default=1)
    created_at = models.DateTimeField(default=now)
    updated_at = models.DateTimeField(default=now)

    class Meta:
        indexes = [  # noqa: RUF012 — Django Meta
            models.Index(fields=["tenant", "trigger", "enabled"], name="kit_ai_rule_trigger"),
        ]

    def __str__(self) -> str:
        return f"{self.name}:{self.trigger}"


class RuleRun(TenantScoped):
    """규칙이 한 번 걸린 기록 — 이벤트를 쏜 트랜잭션에서 쌓이고 워커(`ai.rules`)가 처리한다.

    pending → running → done | failed | skipped. `(rule, dedupe_key)` 유일 — 같은 주기 회차·같은
    대상이 두 번 쌓이지 않는다.
    """

    class Status(models.TextChoices):
        PENDING = "pending"
        RUNNING = "running"
        DONE = "done"
        FAILED = "failed"
        SKIPPED = "skipped"

    id = models.CharField(primary_key=True, max_length=26, default=new_ulid, editable=False)
    rule = models.ForeignKey(Rule, on_delete=models.CASCADE, related_name="runs")
    event = models.CharField(max_length=100)
    dedupe_key = models.CharField(max_length=200)
    fields = models.JSONField(default=dict)
    status = models.CharField(max_length=8, choices=Status.choices, default=Status.PENDING)
    lease_until = models.DateTimeField(null=True, blank=True)
    attempts = models.PositiveSmallIntegerField(default=0)
    ai_run = models.ForeignKey(
        AiRun, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    proposal = models.ForeignKey(
        Proposal, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    # failed·skipped 의 까닭(코드).
    failure = models.CharField(max_length=64, blank=True, default="")
    # 규칙 연쇄 깊이 — 규칙 동작 실행 안에서 쏜 이벤트의 걸림은 부모 걸림 + 1.
    depth = models.PositiveSmallIntegerField(default=0)
    created_at = models.DateTimeField(default=now)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(fields=["rule", "dedupe_key"], name="kit_ai_rulerun_dedupe")
        ]
        indexes = [  # noqa: RUF012 — Django Meta
            models.Index(fields=["status", "lease_until"], name="kit_ai_rulerun_due"),
            models.Index(fields=["rule", "created_at"], name="kit_ai_rulerun_created"),
        ]

    def __str__(self) -> str:
        return f"{self.rule_id}:{self.event}:{self.status}"


class AiAuthored(TenantScoped):
    """AI 가 쓴 텍스트가 들어간 필드의 표시(spec/modules/ai.md 「AI 초안 표시」) → UI 배지.

    `(target_type, target_id, field)` 마다 한 줄 — 마지막으로 쓴 run·제안과 사람이 고쳤나.
    """

    target_type = models.CharField(max_length=100)
    target_id = models.CharField(max_length=64)
    field = models.CharField(max_length=100)
    ai_run = models.ForeignKey(
        AiRun, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    proposal = models.ForeignKey(
        Proposal, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    edited = models.BooleanField(default=False)
    updated_at = models.DateTimeField(default=now)

    class Meta:
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(
                fields=["tenant", "target_type", "target_id", "field"],
                name="kit_ai_authored_unique",
            )
        ]

    def __str__(self) -> str:
        return f"{self.target_type}:{self.target_id}.{self.field}"
