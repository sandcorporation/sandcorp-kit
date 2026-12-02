"""`Payment`·`Refund`·`PaymentEvent`·`WebhookEndpoint`(spec/modules/payments.md 「모델」).

상태 칸(`Payment.status`·`Refund.status`)은 `service` 의 전이표로만 쓴다(조건부 UPDATE,
판 번호 `version`)."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Any, ClassVar, Self, cast

from django.db import models
from django.db.models.signals import pre_save
from django.dispatch import receiver

from sandcorp_kit.core.fields import FieldRule, FieldRules
from sandcorp_kit.core.ids import new_ulid
from sandcorp_kit.core.models import Tenant, TenantManager, TenantScoped
from sandcorp_kit.payments.errors import PeriodClosed


class Payment(TenantScoped):
    """결제 하나 — `id` 가 PG 에 넘기는 주문 id(`orderId`/`payment_id`)다. 금액은 서버 주문에서
    정하고(`prepare`), `adapter`·`account_id` 는 첫 PG 호출 전에 고정한다(M0.1 기록 해석)."""

    class Status(models.TextChoices):
        READY = "ready"
        PENDING = "pending"
        WAITING_DEPOSIT = "waiting_deposit"
        PAID = "paid"
        PARTIAL_CANCELLED = "partial_cancelled"
        CANCELLED = "cancelled"
        FAILED = "failed"
        EXPIRED = "expired"
        UNKNOWN = "unknown"

    id = models.CharField(primary_key=True, max_length=26, default=new_ulid, editable=False)
    order_ref = models.CharField(max_length=191)
    attempt = models.PositiveIntegerField(default=1)
    name = models.CharField(max_length=100, blank=True, default="")
    amount = models.PositiveBigIntegerField()
    currency = models.CharField(max_length=3, default="KRW")
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.READY)
    gateway = models.CharField(max_length=32)
    adapter = models.CharField(max_length=64)
    account_id = models.CharField(max_length=191)
    store_id = models.CharField(max_length=191, blank=True, default="")
    pg_tid = models.CharField(max_length=200, blank=True, default="")
    method = models.CharField(max_length=32, blank=True, default="")
    paid_at = models.DateTimeField(null=True, blank=True)
    receipt_url = models.CharField(max_length=500, blank=True, default="")
    raw = models.JSONField(default=dict, blank=True)
    cancelled_amount = models.PositiveBigIntegerField(default=0)
    last_event_at = models.DateTimeField(null=True, blank=True)
    mismatch = models.CharField(max_length=100, blank=True, default="")
    version = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField()

    kit_fields: ClassVar[FieldRules] = {
        "pg_tid": FieldRule(secret=True),
        "raw": FieldRule(secret=True),
    }
    kit_display: ClassVar[str] = "id"

    class Meta:
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(
                fields=["tenant", "order_ref", "attempt"], name="kit_payments_order_attempt"
            ),
        ]
        indexes = [  # noqa: RUF012 — Django Meta
            models.Index(fields=["tenant", "status", "created_at"], name="kit_payments_status"),
        ]

    def __str__(self) -> str:
        return str(self.pk)


class Refund(TenantScoped):
    """환불 하나 — 환불 가능액 **예약**(`reserved`)으로 시작한다. 응답이 유실되면 `unknown` 으로
    예약을 쥔 채 재조회로 확정한다(해제하지 않는다)."""

    class Status(models.TextChoices):
        RESERVED = "reserved"
        REQUESTED = "requested"
        COMPLETED = "completed"
        FAILED = "failed"
        UNKNOWN = "unknown"

    id = models.CharField(primary_key=True, max_length=26, default=new_ulid, editable=False)
    payment = models.ForeignKey(Payment, on_delete=models.PROTECT, related_name="refunds")
    amount = models.PositiveBigIntegerField()
    reason = models.CharField(max_length=200, blank=True, default="")
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.RESERVED)
    requested_by_user = models.CharField(max_length=191, blank=True, default="")
    idempotency_key = models.CharField(max_length=100)
    pg_cancel_id = models.CharField(max_length=200, blank=True, default="")
    version = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField()
    completed_at = models.DateTimeField(null=True, blank=True)

    kit_fields: ClassVar[FieldRules] = {"pg_cancel_id": FieldRule(secret=True)}
    kit_display: ClassVar[str] = "id"

    class Meta:
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(
                fields=["tenant", "idempotency_key"], name="kit_payments_refund_key"
            ),
        ]
        indexes = [  # noqa: RUF012 — Django Meta
            models.Index(fields=["tenant", "payment", "status"], name="kit_payments_refund_pay"),
        ]

    def __str__(self) -> str:
        return str(self.pk)


class PaymentEvent(TenantScoped):
    """받은 웹훅 중 안정 이벤트 id(`eventId`)가 있는 것 — 같은 id 의 재전송은 재조회 없이 버린다."""

    adapter = models.CharField(max_length=64)
    account_id = models.CharField(max_length=191)
    event_id = models.CharField(max_length=200)
    payment = models.ForeignKey(Payment, on_delete=models.CASCADE, related_name="+")
    received_at = models.DateTimeField()

    class Meta:
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(
                fields=["tenant", "adapter", "account_id", "event_id"],
                name="kit_payments_event_id",
            ),
        ]


class WebhookEndpoint(models.Model):
    """웹훅 주소 하나 — (테넌트, PG, 계정 `ID`)에 묶인다. 주소의 비밀은 해시만 저장하고 처음
    만들 때 한 번만 보인다(토스 결제 웹훅은 서명 머리가 없어 주소의 비밀이 인증이다).

    `TenantScoped` 가 아니다: 웹훅 요청에는 테넌트 문맥이 없고, 이 행이 문맥을 정한다."""

    id = models.CharField(primary_key=True, max_length=26, default=new_ulid, editable=False)
    tenant = models.ForeignKey(Tenant, on_delete=models.PROTECT, related_name="+")
    gateway = models.CharField(max_length=32)
    adapter = models.CharField(max_length=64)
    account_id = models.CharField(max_length=191)
    secret_hash = models.CharField(max_length=64)
    created_at = models.DateTimeField()

    kit_fields: ClassVar[FieldRules] = {"secret_hash": FieldRule(secret=True)}
    kit_display: ClassVar[str] = "id"

    def __str__(self) -> str:
        return str(self.pk)


def _closed(model: type[models.Model], **lookup: object) -> bool:
    """마감한(`closed`) 기간에 걸린 행이 있나 — 테넌트와 무관하게 본다(일괄 우회도 막는다)."""
    manager = model._base_manager  # check_tenancy: allow — 마감 여부는 어느 테넌트 행이든 본다
    return manager.filter(**lookup).exists()


class PeriodQuerySet(models.QuerySet["SettlementPeriod"]):
    """마감한 기간은 `update`·`delete` 가 닿지 않는다(closing → closed 전이는 닫히기 전 행만)."""

    def update(self, **kwargs: Any) -> int:  # Any: QuerySet.update 의 서명 그대로
        if self.filter(status=SettlementPeriod.Status.CLOSED).exists():
            raise PeriodClosed("마감한 정산 기간은 바꿀 수 없다")
        return super().update(**kwargs)  # check_tenancy: allow — 가드 본체(거름은 scoped_update)

    def delete(self) -> tuple[int, dict[str, int]]:
        if self.filter(status=SettlementPeriod.Status.CLOSED).exists():
            raise PeriodClosed("마감한 정산 기간은 지울 수 없다")
        return super().delete()


class PeriodManager(TenantManager["SettlementPeriod"]):
    _queryset_class = PeriodQuerySet


class SettlementPeriod(TenantScoped):
    """정산 기간 하나 — `[starts_at, ends_at)`. 상태는 `settlement` 의 전이표로만 쓴다
    (open → closing → closed). 마감하면 기간·정규 줄은 불변이다."""

    class Status(models.TextChoices):
        OPEN = "open"
        CLOSING = "closing"
        CLOSED = "closed"

    id = models.CharField(primary_key=True, max_length=26, default=new_ulid, editable=False)
    key = models.CharField(max_length=40)
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField()
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.OPEN)
    closing_at = models.DateTimeField(null=True, blank=True)
    closed_at = models.DateTimeField(null=True, blank=True)
    version = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField()

    kit_display: ClassVar[str] = "key"
    objects: ClassVar[PeriodManager] = PeriodManager()

    class Meta:
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(fields=["tenant", "key"], name="kit_payments_period_key"),
        ]

    def delete(self, *args: Any, **kwargs: Any) -> tuple[int, dict[str, int]]:  # Any: 서명 그대로
        if _closed(SettlementPeriod, pk=self.pk, status=self.Status.CLOSED):
            raise PeriodClosed("마감한 정산 기간은 지울 수 없다")
        return super().delete(*args, **kwargs)

    @classmethod
    def unscoped(cls, *, reason: str) -> models.QuerySet[Self]:
        """관리자 우회도 마감 가드는 그대로 — 거르지 않을 뿐 `PeriodQuerySet` 이다."""
        super().unscoped(reason=reason)  # 감사 1건
        return cast("models.QuerySet[Self]", PeriodQuerySet(model=cls))

    def __str__(self) -> str:
        return self.key


@receiver(pre_save, sender=SettlementPeriod, dispatch_uid="kit_payments.period_closed_guard")
def _guard_period_save(
    sender: type[SettlementPeriod], instance: SettlementPeriod, **kwargs: object
) -> None:
    """닫은 기간 행은 저장하지 못한다(`save` 를 덮어쓰지 않고 신호로 건다)."""
    if instance.pk is not None and _closed(
        SettlementPeriod, pk=instance.pk, status=SettlementPeriod.Status.CLOSED
    ):
        raise PeriodClosed("마감한 정산 기간은 바꿀 수 없다")


class LineQuerySet(models.QuerySet["SettlementLine"]):
    """마감한 기간의 줄에는 조정 줄 추가만 허용한다 — `update`·`delete`·`bulk_update`·
    `bulk_create`(정규 줄·덮어쓰기) 모두."""

    def _in_closed(self) -> bool:
        return self.filter(period__status=SettlementPeriod.Status.CLOSED).exists()

    def update(self, **kwargs: Any) -> int:  # Any: QuerySet.update 의 서명 그대로
        moves_to = kwargs.get("period", kwargs.get("period_id"))
        if self._in_closed() or _closed_target(moves_to):
            raise PeriodClosed("마감한 정산 기간의 줄은 바꿀 수 없다")
        return super().update(**kwargs)  # check_tenancy: allow — 가드 본체(거름은 scoped_update)

    def delete(self) -> tuple[int, dict[str, int]]:
        if self._in_closed():
            raise PeriodClosed("마감한 정산 기간의 줄은 지울 수 없다")
        return super().delete()

    def bulk_update(  # type: ignore[override]
        self, objs: Iterable[SettlementLine], fields: Sequence[str], batch_size: int | None = None
    ) -> int:
        rows = list(objs)
        if any(
            _closed(
                SettlementLine,
                pk=row.pk,
                period__status=SettlementPeriod.Status.CLOSED,
            )
            or _closed_target(row.period_id)
            for row in rows
        ):
            raise PeriodClosed("마감한 정산 기간의 줄은 바꿀 수 없다")
        return super().bulk_update(  # check_tenancy: allow — 가드 본체(거름은 scoped_bulk_update)
            rows, fields, batch_size
        )

    def bulk_create(
        self, objs: Iterable[SettlementLine], *args: Any, **kwargs: Any
    ) -> list[SettlementLine]:  # Any: QuerySet.bulk_create 의 서명 그대로
        rows = list(objs)
        for row in rows:
            row.check_insertable()
        if (kwargs.get("update_conflicts") or kwargs.get("ignore_conflicts")) and any(
            _closed_target(row.period_id) for row in rows
        ):
            raise PeriodClosed("마감한 정산 기간에는 조정 줄 추가만 된다")
        return super().bulk_create(  # check_tenancy: allow — 가드 본체(거름은 scoped_bulk_create)
            rows, *args, **kwargs
        )


def _closed_target(period_id: object) -> bool:
    if isinstance(period_id, models.Model):
        period_id = period_id.pk
    return period_id is not None and _closed(
        SettlementPeriod, pk=period_id, status=SettlementPeriod.Status.CLOSED
    )


class LineManager(TenantManager["SettlementLine"]):
    _queryset_class = LineQuerySet


class SettlementLine(TenantScoped):
    """정산 줄 — (기간, 정산 대상)마다 정규 줄 하나(`seq=0`)와, 마감 뒤 고칠 것을 더하는 조정
    줄(`seq` 1…, 음수 가능). 금액은 정수(원)다."""

    class Kind(models.TextChoices):
        REGULAR = "regular"
        ADJUSTMENT = "adjustment"

    id = models.CharField(primary_key=True, max_length=26, default=new_ulid, editable=False)
    period = models.ForeignKey(SettlementPeriod, on_delete=models.PROTECT, related_name="lines")
    kind = models.CharField(max_length=16, choices=Kind.choices, default=Kind.REGULAR)
    seq = models.PositiveIntegerField(default=0)
    target = models.CharField(max_length=191)
    payment_count = models.IntegerField(default=0)
    gross = models.BigIntegerField(default=0)
    refunded = models.BigIntegerField(default=0)
    fee = models.BigIntegerField(default=0)
    payout = models.BigIntegerField(default=0)
    note = models.CharField(max_length=200, blank=True, default="")
    created_by = models.CharField(max_length=191, blank=True, default="")
    created_at = models.DateTimeField()

    kit_display: ClassVar[str] = "id"
    objects: ClassVar[LineManager] = LineManager()

    class Meta:
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(
                fields=["tenant", "period", "target", "seq"], name="kit_payments_line_seq"
            ),
        ]

    @classmethod
    def unscoped(cls, *, reason: str) -> models.QuerySet[Self]:
        """관리자 우회도 마감 가드는 그대로 — 거르지 않을 뿐 `LineQuerySet` 이다."""
        super().unscoped(reason=reason)  # 감사 1건
        return cast("models.QuerySet[Self]", LineQuerySet(model=cls))

    def check_insertable(self) -> None:
        """마감한 기간에는 새 조정 줄만 들어간다."""
        if _closed_target(self.period_id) and self.kind != self.Kind.ADJUSTMENT:
            raise PeriodClosed("마감한 정산 기간에는 조정 줄만 더할 수 있다")

    def save(self, *args: Any, **kwargs: Any) -> None:  # Any: Model.save 서명을 그대로 넘긴다
        stored = self.pk is not None and _closed(
            SettlementLine, pk=self.pk, period__status=SettlementPeriod.Status.CLOSED
        )
        if stored:
            raise PeriodClosed("마감한 정산 기간의 줄은 바꿀 수 없다")
        self.check_insertable()
        if _closed_target(self.period_id):  # 조정 줄 추가 — 같은 pk 를 덮어쓰지 못하게 삽입만
            kwargs["force_insert"] = True
        super().save(*args, **kwargs)

    def delete(self, *args: Any, **kwargs: Any) -> tuple[int, dict[str, int]]:  # Any: 서명 그대로
        if _closed_target(self.period_id):
            raise PeriodClosed("마감한 정산 기간의 줄은 지울 수 없다")
        return super().delete(*args, **kwargs)

    def __str__(self) -> str:
        return str(self.pk)
