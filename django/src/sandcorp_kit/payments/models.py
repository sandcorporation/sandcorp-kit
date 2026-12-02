"""`Payment`·`Refund`·`PaymentEvent`·`WebhookEndpoint`(spec/modules/payments.md 「모델」).

상태 칸(`Payment.status`·`Refund.status`)은 `service` 의 전이표로만 쓴다(조건부 UPDATE,
판 번호 `version`)."""

from __future__ import annotations

from typing import ClassVar

from django.db import models

from sandcorp_kit.core.fields import FieldRule, FieldRules
from sandcorp_kit.core.ids import new_ulid
from sandcorp_kit.core.models import Tenant, TenantScoped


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
