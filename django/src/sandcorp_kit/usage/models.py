"""`UsageBucket`(일 집계·보고용)·`UsageCounter`(한도가 읽는 카운터) — spec/modules/usage.md.

한도의 정본은 카운터다. 버킷은 보고용이라 한도 판정은 버킷을 읽지 않고, 버킷에서 카운터를
다시 만들지 않는다. 두 모델 모두 같은 키의 동시 쓰기를 DB 안의 식(`used = used + n`)으로
더한다(`sandcorp_kit.usage.add`).
"""

from __future__ import annotations

from decimal import Decimal

from django.db import models

from sandcorp_kit.core.models import TenantScoped

# 열 길이 — 유일 키 `(tenant, date, subject, call_type, model)` 이 MySQL 인덱스 한도(3072바이트,
# utf8mb4 4바이트) 안에 든다.
SUBJECT_MAX = 120
CALL_TYPE_MAX = 64
MODEL_MAX = 160


class UsageBucket(TenantScoped):
    """테넌트·날짜(`USAGE["TZ"]`)·주체·용도·모델별 일 집계.

    `cost_usd` 는 토큰 × 단가로 계산한 값(소수 6자리 올림 합), `unpriced_requests` 는 단가를
    몰라 비용을 더하지 못한 호출 수 — 비용 0 이 아니라 「모름」이다. `subject=""` 는 주체 없음.
    """

    SOURCE_RECORD = "record"

    date = models.DateField()
    subject = models.CharField(max_length=SUBJECT_MAX, blank=True, default="")
    call_type = models.CharField(max_length=CALL_TYPE_MAX)
    model = models.CharField(max_length=MODEL_MAX)
    requests = models.BigIntegerField(default=0)
    input_tokens = models.BigIntegerField(default=0)
    output_tokens = models.BigIntegerField(default=0)
    cached_tokens = models.BigIntegerField(default=0)
    cost_usd = models.DecimalField(max_digits=18, decimal_places=6, default=Decimal(0))
    # 정산이 끝내 오지 않아 예약액으로 확정한 비용 — `cost_usd`(토큰 × 단가)와 따로 둔다
    # (다시 계산은 앞의 것만).
    estimated_cost_usd = models.DecimalField(max_digits=18, decimal_places=6, default=Decimal(0))
    unpriced_requests = models.BigIntegerField(default=0)
    source = models.CharField(max_length=16, default=SOURCE_RECORD)
    # 요청·토큰 열이 다 있던 행이면 참(비용만 있던 옛 행은 거짓 — 토큰 0 은 「모름」).
    complete = models.BooleanField(default=True)

    class Meta:
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(
                fields=["tenant", "date", "subject", "call_type", "model"],
                name="kit_usage_bucket_key",
            )
        ]

    def __str__(self) -> str:
        return f"{self.date} {self.call_type} {self.model}: {self.requests}"


class UsageCounter(TenantScoped):
    """한도 규칙이 읽는 카운터 — `(tenant, rule_key, scope_key, window_key)` 하나가 한 행.

    `scope_key` 는 범위의 값(`tenant` 범위는 `-`), `window_key` 는 `YYYY-MM-DD`(일 창).
    `used` 는 정수 — 요청 수는 그대로, 토큰은 토큰 수, 비용은 마이크로달러(10⁻⁶ USD)라
    DB 가 어떤 것이든 더하고 견주는 값이 정확하다(소수 비교 오차가 한도 경계에 끼지 않는다).
    """

    rule_key = models.CharField(max_length=100)
    scope_key = models.CharField(max_length=200)
    window_key = models.CharField(max_length=32)
    used = models.BigIntegerField(default=0)
    # 열린 예약이 잡은 양 — 한도 판정은 `used + reserved`.
    reserved = models.BigIntegerField(default=0)
    # 창이 끝나는 시각 — `Retry-After`·`prune` 의 기준. 누적 창은 없음.
    window_end = models.DateTimeField(null=True)
    # soft 규칙이 이 창에서 한도를 넘어 경보를 낸 시각 — 창마다 한 번(`NULL` 인 행만 표시한다).
    warned_at = models.DateTimeField(null=True)

    class Meta:
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(
                fields=["tenant", "rule_key", "scope_key", "window_key"],
                name="kit_usage_counter_key",
            )
        ]

    def __str__(self) -> str:
        return f"{self.rule_key}/{self.scope_key}/{self.window_key}: {self.used}"


class UsageLimit(TenantScoped):
    """테넌트별 한도 값 — 규칙의 모양(범위·측정값·창)은 배포 선언이고 **값**만 테넌트마다 바꾼다.

    `(tenant, rule_key)` 유일. 읽기 순서는 이 행 → 설정(`USAGE["RULES"]`) → 코드 기본값이고
    한도는 호출마다 읽어서 쓰므로 바꾸면 다음 호출부터 적용된다. 쓰기는 `limits.set_limit` 하나 —
    행 잠금 → `version + 1` → 감사 한 행(같은 트랜잭션).
    """

    rule_key = models.CharField(max_length=100)
    # 규칙이 세는 값의 단위(요청 수·토큰·마이크로달러) — `Rule.limit` 과 같다.
    limit = models.BigIntegerField()
    mode = models.CharField(max_length=8)
    enabled = models.BooleanField(default=True)
    version = models.PositiveIntegerField(default=1)
    updated_at = models.DateTimeField()

    class Meta:
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(fields=["tenant", "rule_key"], name="kit_usage_limit_key")
        ]

    def __str__(self) -> str:
        return f"{self.rule_key}: {self.limit} {self.mode}{'' if self.enabled else ' (off)'}"


class UsageReservation(TenantScoped):
    """호출 앞에 잡은 상한 — `open → settled·released·expired`(전이표 `reservation.RESERVATIONS`).

    `amounts` 는 요청받은 원래 상한(요청 수·토큰·최대 비용), `holds` 는 어느 카운터에 얼마를
    잡았는지 — 맞는 규칙이 없어 `holds` 가 비어도 행은 만든다(만료 때 `amounts`·`bucket_date`
    대로 버킷에 쌓는다).
    `bucket_date`·`call_type`·`model`·`subject` 는 정산·만료가 버킷에 더할 귀속이다(월 경계를 넘긴
    호출도 예약한 날짜·달에 정산한다).
    """

    class Status(models.TextChoices):
        OPEN = "open"
        SETTLED = "settled"
        RELEASED = "released"
        EXPIRED = "expired"

    status = models.CharField(max_length=16, choices=Status.choices, default=Status.OPEN)
    call_type = models.CharField(max_length=CALL_TYPE_MAX)
    model = models.CharField(max_length=MODEL_MAX)
    subject = models.CharField(max_length=SUBJECT_MAX, blank=True, default="")
    # {"requests": int, "tokens": int, "cost_usd": "<소수 6자리>"}
    amounts = models.JSONField(default=dict)
    bucket_date = models.DateField()
    # [{"rule": 규칙 key, "scope": scope_key, "window": window_key,
    #   "measure": 측정값, "amount": 정수}]
    holds = models.JSONField(default=list)
    created_at = models.DateTimeField()
    expires_at = models.DateTimeField()
    closed_at = models.DateTimeField(null=True)

    class Meta:
        indexes = [  # noqa: RUF012 — Django Meta
            models.Index(fields=["tenant", "status", "expires_at"], name="kit_usage_resv_due")
        ]

    def __str__(self) -> str:
        return f"{self.pk} {self.call_type} {self.model}: {self.status}"


class UsageMigration(TenantScoped):
    """데이터 이전의 진행 상태 — 테넌트마다 한 행(`name` 은 이전 이름, 지금은 `from_ai`).

    ai 의 원화 데이터를 USD 로 옮기는 이전(`kit_ai.0007_usage_from_ai`)이 쓴다. `ratio`(원/달러)는
    이전을 시작할 때 정한 값 하나이고 재개·되돌림은 설정을 다시 읽지 않고 이 값만 쓴다.
    `fingerprint` 는 시작 때 잰 옛 쓰기 지문 — `kit_ai.0008` 이 지우기 직전에 다시 재서 견준다.
    `aborted` 는 자동 복구 없는 멈춤이다(`reason` 에 까닭).
    """

    class Status(models.TextChoices):
        COPYING = "copying"
        DONE = "done"
        ABORTED = "aborted"

    name = models.CharField(max_length=32)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.COPYING)
    ratio = models.DecimalField(max_digits=18, decimal_places=6)
    fingerprint = models.JSONField(default=dict)
    reason = models.TextField(blank=True, default="")
    updated_at = models.DateTimeField()

    class Meta:
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(fields=["tenant", "name"], name="kit_usage_migration_key")
        ]

    def __str__(self) -> str:
        return f"{self.name}: {self.status}"
