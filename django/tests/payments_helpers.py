"""결제 시험 도우미 — 테넌트·주체·주문 해석기·가짜 PG 초기화."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import Conflict, NotFound
from sandcorp_kit.core.ext.testing import for_this_test
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.principal import SESSION_ISSUER, Principal
from sandcorp_kit.payments import fake, service
from sandcorp_kit.payments.models import Payment
from sandcorp_kit.payments.orders import RESOLVERS, Order

PAY = frozenset({"payments.pay", "payments.read"})
REFUND = frozenset({"payments.refund", "payments.read"})
GATEWAY = "toss"  # 바인딩 없는 시험 환경에서는 암묵 fake 어댑터가 받는다


def principal(tenant: Tenant, *scopes: str, user: str = "u1") -> Principal:
    return Principal(
        iss=SESSION_ISSUER,
        sub=user,
        kind="user",
        via="web",
        user_id=user,
        tenant_id=tenant.pk,
        scopes=frozenset(scopes),
    )


@dataclass
class Shop:
    hanbit: Tenant
    dasom: Tenant
    prices: dict[str, int]
    closed: set[str]

    def payer(self, tenant: Tenant | None = None) -> Principal:
        return principal(tenant or self.hanbit, *PAY)

    def admin(self, tenant: Tenant | None = None) -> Principal:
        return principal(tenant or self.hanbit, *PAY, *REFUND, user="admin")

    def start(self, order: str = "o1", *, tenant: Tenant | None = None) -> Payment:
        who = tenant or self.hanbit
        with with_tenant(who):
            return service.prepare(self.payer(who), f"order:{order}", gateway=GATEWAY).payment

    def paid(self, order: str = "o1", *, tenant: Tenant | None = None) -> Payment:
        """결제를 시작하고 PG 승인까지 끝낸 결제."""
        who = tenant or self.hanbit
        payment = self.start(order, tenant=who)
        with with_tenant(who):
            return service.complete(self.payer(who), payment.pk, result(payment))


def result(payment: Payment, **fields: str) -> dict[str, str]:
    return {"paymentKey": "pk", "orderId": payment.pk, "amount": str(payment.amount)} | fields


def open_shop() -> Iterator[Shop]:
    """두 학원, 주문 `order:<id>`(금액은 `prices`), 초기화된 가짜 PG — 각 시험 파일의 `shop`
    fixture 가 `yield from` 으로 쓴다."""
    fake.PG.reset()
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛")
    dasom = Tenant.objects.create(slug="dasom", name="다솜")
    prices = {"o1": 15000, "o2": 30000}
    closed: set[str] = set()

    def resolve(who: Principal, ident: str) -> Order:
        if ident not in prices:
            raise NotFound("주문이 없다")
        if ident in closed:
            raise Conflict("이미 닫힌 주문")
        return Order(prices[ident], f"주문 {ident}")

    for_this_test(RESOLVERS.override({"order": resolve}))
    yield Shop(hanbit, dasom, prices, closed)
    fake.PG.reset()
