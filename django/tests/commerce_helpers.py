"""커머스 시험 도우미 — 테넌트·상품·주체·결제 시작과 승인."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from sandcorp_kit.commerce.models import Order, Product, Sku
from sandcorp_kit.commerce.service import create_order
from sandcorp_kit.core import worker
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.payments import fake, service
from sandcorp_kit.payments.models import Payment
from tests.payments_helpers import GATEWAY, principal, result

BUY = ("commerce.order", "payments.pay", "payments.read")


@dataclass
class Store:
    hanbit: Tenant
    dasom: Tenant
    pen: Sku  # 옵션 없는 상품, 재고 5, 1,000원
    note: Sku  # 재고 2, 3,000원
    inactive: Sku

    def buyer(self, user: str = "u1", tenant: Tenant | None = None) -> Principal:
        return principal(tenant or self.hanbit, *BUY, user=user)

    def manager(self, user: str = "boss") -> Principal:
        return principal(self.hanbit, *BUY, "commerce.order.manage", user=user)

    def order(self, *lines: tuple[Sku, int], who: Principal | None = None) -> Order:
        with with_tenant(self.hanbit):
            return create_order(
                who or self.buyer(),
                [{"sku": sku.pk, "quantity": quantity} for sku, quantity in lines],
            )

    def start(self, order: Order, who: Principal | None = None) -> Payment:
        with with_tenant(self.hanbit):
            return service.prepare(who or self.buyer(), f"ord:{order.pk}", gateway=GATEWAY).payment

    def pay(self, order: Order, who: Principal | None = None) -> Payment:
        """결제를 시작하고 PG 승인까지 끝낸다(사건은 아직 배달 전)."""
        payment = self.start(order, who)
        with with_tenant(self.hanbit):
            return service.complete(who or self.buyer(), payment.pk, result(payment))

    def deliver(self) -> None:
        worker.run_once("w1")

    def stock(self, sku: Sku) -> int:
        with with_tenant(self.hanbit):
            return Sku.objects.get(pk=sku.pk).stock

    def reload(self, order: Order) -> Order:
        with with_tenant(self.hanbit):
            return Order.objects.get(pk=order.pk)


def build_store() -> Store:
    """상점 행을 만든다(공유 준비의 `build` — 메모리 PG 는 건드리지 않는다)."""
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛")
    dasom = Tenant.objects.create(slug="dasom", name="다솜")
    with with_tenant(hanbit):
        pen_product = Product.objects.create(name="볼펜", created_at=now())
        note_product = Product.objects.create(name="공책", created_at=now())
        off_product = Product.objects.create(name="단종", status="archived", created_at=now())
        pen = Sku.objects.create(product=pen_product, name="", price=1000, stock=5)
        note = Sku.objects.create(product=note_product, name="A5", price=3000, stock=2)
        inactive = Sku.objects.create(product=off_product, name="", price=500, stock=9)
    return Store(hanbit, dasom, pen, note, inactive)


@contextmanager
def enter_store(store: Store) -> Iterator[Store]:
    """시험마다 메모리 PG 를 비우고 건넨다(공유 준비의 `enter`)."""
    fake.PG.reset()
    try:
        yield store
    finally:
        fake.PG.reset()


def open_store() -> Iterator[Store]:
    with enter_store(build_store()) as store:
        yield store
