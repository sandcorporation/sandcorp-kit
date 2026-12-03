"""`Product`·`OptionAxis`·`OptionValue`·`Sku`·`SkuValue`·`Order`·`OrderLine`·`StockMovement`·`Cart`·`CartLine`
(spec/modules/commerce.md 「모델」).

`Order.status` 는 `service.COMMERCE` 전이표로만 쓰고(조건부 UPDATE), `Sku.stock` 은 `service` 의
조건부 차감으로만 줄인다. 모든 모델은 테넌트 행이고 교차 테넌트 FK 는 `save` 가 막는다."""

from __future__ import annotations

from typing import Any, ClassVar

from django.db import models

from sandcorp_kit.core.fields import FieldRule, FieldRules
from sandcorp_kit.core.ids import new_ulid
from sandcorp_kit.core.models import TenantScoped

SCOPE_PRODUCT_COST = "commerce.cost"


class Product(TenantScoped):
    """상품 — `archived` 는 더 팔지 않는다(주문 거부). `cost`(원가)는 `commerce.cost`
    를 가진 사람만 본다(목록·출력 모두)."""

    class Status(models.TextChoices):
        ACTIVE = "active"
        ARCHIVED = "archived"

    id = models.CharField(primary_key=True, max_length=26, default=new_ulid, editable=False)
    name = models.CharField(max_length=200)
    description = models.TextField(blank=True, default="", db_default="")
    status = models.CharField(
        max_length=16, choices=Status.choices, default=Status.ACTIVE, db_default="active"
    )
    cost = models.PositiveBigIntegerField(null=True, blank=True)
    created_at = models.DateTimeField()

    kit_fields: ClassVar[FieldRules] = {"cost": FieldRule(read_scope=SCOPE_PRODUCT_COST)}
    kit_display: ClassVar[str] = "name"

    class Meta:
        indexes = [  # noqa: RUF012 — Django Meta
            models.Index(fields=["tenant", "status"], name="kit_commerce_product_status"),
        ]

    def __str__(self) -> str:
        return self.name


class OptionAxis(TenantScoped):
    """옵션 축(예: 학년·권) — 상품당 최대 3개. `position`(0~2)이 순서이자 DB 가 지키는 상한이다."""

    MAX_PER_PRODUCT: ClassVar[int] = 3

    id = models.CharField(primary_key=True, max_length=26, default=new_ulid, editable=False)
    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name="axes")
    name = models.CharField(max_length=100)
    position = models.PositiveSmallIntegerField()

    kit_fields: ClassVar[FieldRules] = {}
    kit_display: ClassVar[str] = "name"

    class Meta:
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(fields=["product", "position"], name="kit_commerce_axis_pos"),
            models.UniqueConstraint(fields=["product", "name"], name="kit_commerce_axis_name"),
            models.CheckConstraint(
                condition=models.Q(position__lt=3), name="kit_commerce_axis_max"
            ),
        ]

    def __str__(self) -> str:
        return self.name


class OptionValue(TenantScoped):
    """옵션 값(예: 1학년·상권)."""

    id = models.CharField(primary_key=True, max_length=26, default=new_ulid, editable=False)
    axis = models.ForeignKey(OptionAxis, on_delete=models.PROTECT, related_name="values")
    name = models.CharField(max_length=100)

    kit_fields: ClassVar[FieldRules] = {}
    kit_display: ClassVar[str] = "name"

    class Meta:
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(fields=["axis", "name"], name="kit_commerce_value_name"),
        ]

    def __str__(self) -> str:
        return self.name


class Sku(TenantScoped):
    """판매 단위 — 옵션 값 조합 하나. 옵션 없는 상품은 SKU 하나(`name`·`combo_key` 비움)다.

    `combo_key` 는 축 순서대로 이은 옵션 값 id(옵션 없으면 빈 값)이고 (상품, 조합) 유일 제약이
    같은 조합 둘을 DB 에서도 막는다(MySQL 에는 부분 유일 인덱스가 없어 일반 유일 제약).
    재고는 `stock`, 바뀔 때마다 `stock_revision` 이 오른다."""

    id = models.CharField(primary_key=True, max_length=26, default=new_ulid, editable=False)
    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name="skus")
    name = models.CharField(max_length=200, blank=True, default="")
    combo_key = models.CharField(max_length=120, blank=True, default="", db_default="")
    price = models.PositiveBigIntegerField()
    stock = models.BigIntegerField(default=0)
    stock_revision = models.PositiveBigIntegerField(default=0)
    active = models.BooleanField(default=True)

    kit_fields: ClassVar[FieldRules] = {}
    kit_display: ClassVar[str] = "id"

    class Meta:
        constraints = [  # noqa: RUF012 — Django Meta
            models.CheckConstraint(condition=models.Q(stock__gte=0), name="kit_commerce_sku_stock"),
            models.UniqueConstraint(
                fields=["tenant", "product", "combo_key"], name="kit_commerce_sku_combo"
            ),
        ]
        indexes = [  # noqa: RUF012 — Django Meta
            models.Index(fields=["tenant", "product"], name="kit_commerce_sku_product"),
        ]

    def __str__(self) -> str:
        return str(self.pk)


class SkuValue(TenantScoped):
    """SKU 가 고른 옵션 값 — 축마다 하나(옵션 없는 SKU 는 줄이 없다)."""

    id = models.CharField(primary_key=True, max_length=26, default=new_ulid, editable=False)
    sku = models.ForeignKey(Sku, on_delete=models.PROTECT, related_name="choices")
    value = models.ForeignKey(OptionValue, on_delete=models.PROTECT, related_name="+")

    kit_fields: ClassVar[FieldRules] = {}
    kit_display: ClassVar[str] = "id"

    class Meta:
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(fields=["sku", "value"], name="kit_commerce_skuvalue_pair"),
        ]

    def __str__(self) -> str:
        return str(self.pk)


class Order(TenantScoped):
    """주문 — 금액은 서버가 SKU 가격에서 계산한다. `payment_id` 는 결속된 M9 결제의 id(FK 가
    아니다 — 결제 행은 다른 모듈 것)이고 한 번만 묶인다."""

    class Status(models.TextChoices):
        PENDING_PAYMENT = "pending_payment"
        PAID = "paid"
        FULFILLED = "fulfilled"
        CANCELLED = "cancelled"
        REFUND_REQUIRED = "refund_required"
        REFUNDED = "refunded"

    id = models.CharField(primary_key=True, max_length=26, default=new_ulid, editable=False)
    buyer_id = models.CharField(max_length=191)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING_PAYMENT)
    subtotal = models.PositiveBigIntegerField()
    adjustment_total = models.BigIntegerField(default=0)
    total = models.PositiveBigIntegerField()
    currency = models.CharField(max_length=3, default="KRW")
    payment_id = models.CharField(max_length=26, null=True, blank=True)  # noqa: DJ001 — NULL 은 「아직 결제가 묶이지 않음」이고 (tenant, payment_id) 유일 제약은 NULL 끼리 겹쳐도 된다
    created_at = models.DateTimeField()

    kit_fields: ClassVar[FieldRules] = {}
    kit_display: ClassVar[str] = "id"

    class Meta:
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(fields=["tenant", "payment_id"], name="kit_commerce_order_pay"),
        ]
        indexes = [  # noqa: RUF012 — Django Meta
            models.Index(
                fields=["tenant", "buyer_id", "created_at"], name="kit_commerce_order_buyer"
            ),
        ]

    def __str__(self) -> str:
        return str(self.pk)


class OrderLine(TenantScoped):
    """주문 줄 — 주문 시점의 이름·단가를 그대로 적어 둔다(상품이 바뀌어도 주문은 그대로)."""

    id = models.CharField(primary_key=True, max_length=26, default=new_ulid, editable=False)
    order = models.ForeignKey(Order, on_delete=models.PROTECT, related_name="lines")
    sku = models.ForeignKey(Sku, on_delete=models.PROTECT, related_name="+")
    product_name = models.CharField(max_length=200)
    option_name = models.CharField(max_length=200, blank=True, default="")
    unit_price = models.PositiveBigIntegerField()
    quantity = models.PositiveIntegerField()

    kit_fields: ClassVar[FieldRules] = {}
    kit_display: ClassVar[str] = "id"

    class Meta:
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(fields=["order", "sku"], name="kit_commerce_line_sku"),
        ]

    def __str__(self) -> str:
        return str(self.pk)


class StockMovement(TenantScoped):
    """재고 변동 장부 — 덧붙이기만 한다(고치기·지우기는 `ImmutableRow`). 같은 (주문, SKU, 까닭)은
    한 번뿐이고(주문이 없는 운영 조정은 이 제약에 걸리지 않는다), `dedupe_key` 는 같은 사건·같은
    조정 요청이 다시 와도 한 줄만 남게 한다. 판매(`sale`)는 주문에 묶이고, 운영 조정(`adjust`·
    `restock`)은 `actor`·`reason` 을 남긴다."""

    class Cause(models.TextChoices):
        SALE = "sale"
        ADJUST = "adjust"
        RESTOCK = "restock"

    id = models.CharField(primary_key=True, max_length=26, default=new_ulid, editable=False)
    order = models.ForeignKey(
        Order, on_delete=models.PROTECT, related_name="movements", null=True, blank=True
    )
    sku = models.ForeignKey(Sku, on_delete=models.PROTECT, related_name="movements")
    cause = models.CharField(max_length=16, choices=Cause.choices)
    delta = models.BigIntegerField()
    dedupe_key = models.CharField(max_length=191)
    actor = models.CharField(max_length=191, blank=True, default="", db_default="")
    reason = models.CharField(max_length=200, blank=True, default="", db_default="")
    created_at = models.DateTimeField()

    kit_fields: ClassVar[FieldRules] = {}
    kit_display: ClassVar[str] = "id"

    class Meta:
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(
                fields=["order", "sku", "cause"], name="kit_commerce_movement_cause"
            ),
            models.UniqueConstraint(
                fields=["tenant", "dedupe_key"], name="kit_commerce_movement_key"
            ),
            models.CheckConstraint(
                condition=~models.Q(delta=0), name="kit_commerce_movement_delta"
            ),
        ]

    def save(self, *args: Any, **kwargs: Any) -> None:
        if not self._state.adding:
            raise ImmutableRow("재고 변동 장부는 고칠 수 없다")
        super().save(*args, **kwargs)

    def delete(self, *args: Any, **kwargs: Any) -> tuple[int, dict[str, int]]:
        raise ImmutableRow("재고 변동 장부는 지울 수 없다")

    def __str__(self) -> str:
        return str(self.pk)


class ImmutableRow(RuntimeError):
    """덧붙이기 전용 행을 고치거나 지우려 했다."""


class Cart(TenantScoped):
    """장바구니 — 로그인한 사용자 한 명에 테넌트당 하나(DB 유일). 비로그인 장바구니는 없다."""

    id = models.CharField(primary_key=True, max_length=26, default=new_ulid, editable=False)
    owner_id = models.CharField(max_length=191)
    created_at = models.DateTimeField()

    kit_fields: ClassVar[FieldRules] = {}
    kit_display: ClassVar[str] = "id"

    class Meta:
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(fields=["tenant", "owner_id"], name="kit_commerce_cart_user"),
        ]

    def __str__(self) -> str:
        return str(self.pk)


class CartLine(TenantScoped):
    """장바구니 줄 — 가격은 담지 않는다(주문할 때 SKU 의 그때 가격). 재고도 잡지 않는다."""

    id = models.CharField(primary_key=True, max_length=26, default=new_ulid, editable=False)
    cart = models.ForeignKey(Cart, on_delete=models.CASCADE, related_name="lines")
    sku = models.ForeignKey(Sku, on_delete=models.PROTECT, related_name="+")
    quantity = models.PositiveIntegerField()
    created_at = models.DateTimeField()

    kit_fields: ClassVar[FieldRules] = {}
    kit_display: ClassVar[str] = "id"

    class Meta:
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(fields=["cart", "sku"], name="kit_commerce_cartline_sku"),
            models.CheckConstraint(
                condition=models.Q(quantity__gt=0), name="kit_commerce_cartline_qty"
            ),
        ]

    def __str__(self) -> str:
        return str(self.pk)


class ChannelSync(TenantScoped):
    """판매 채널별 마지막 반영 기록 — (채널 키, 대상) 하나에 한 줄, `revision` 은 내려가지 않는다.
    재고 줄의 `revision` 은 채널이 받은 `Sku.stock_revision` 이다."""

    class Subject(models.TextChoices):
        STOCK = "stock"
        PRODUCT = "product"

    id = models.CharField(primary_key=True, max_length=26, default=new_ulid, editable=False)
    channel = models.CharField(max_length=16)
    subject_type = models.CharField(max_length=16, choices=Subject.choices)
    subject_id = models.CharField(max_length=26)
    revision = models.PositiveBigIntegerField(default=0)
    stock = models.BigIntegerField(null=True)
    applied_at = models.DateTimeField()

    kit_fields: ClassVar[FieldRules] = {}
    kit_display: ClassVar[str] = "id"

    class Meta:
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(
                fields=["tenant", "channel", "subject_type", "subject_id"],
                name="kit_commerce_chsync_subject",
            ),
        ]

    def __str__(self) -> str:
        return str(self.pk)
