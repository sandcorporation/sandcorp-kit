"""주문 결속 — 결제 금액은 **서버가 주문에서 다시 계산**한다(클라이언트가 보낸 금액을 믿지 않는다).

고객 앱은 주문 종류마다 해석기를 등록한다(`@order_resolver("booking")`). `order_ref` 는
`<종류>:<id>` 이고, 해석기는 주문의 금액·이름을 돌려주며 주체가 그 주문을 결제할 수 있는지
(소유·상태)를 스스로 판단해 `NotFound`·`NotPermitted`·`Conflict` 로 거절한다.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from sandcorp_kit.core.errors import KitConfigError, NotFound
from sandcorp_kit.core.ext.registry import Registry
from sandcorp_kit.core.principal import Principal


@dataclass(frozen=True, slots=True)
class Order:
    amount: int
    name: str = ""
    currency: str = "KRW"


Resolver = Callable[[Principal, str], Order]

RESOLVERS: Registry[str, Resolver] = Registry("payments.orders")


def order_resolver(kind: str) -> Callable[[Resolver], Resolver]:
    def register(fn: Resolver) -> Resolver:
        RESOLVERS.register(kind, fn)
        return fn

    return register


def resolve_order(principal: Principal, order_ref: str) -> Order:
    kind, sep, ident = order_ref.partition(":")
    if not sep or not ident:
        raise NotFound("주문이 없다")
    resolver = RESOLVERS.get(kind)
    if resolver is None:
        raise NotFound("주문이 없다")
    order = resolver(principal, ident)
    if order.amount <= 0:
        raise KitConfigError(f"주문 해석기 {kind!r} 가 0 이하 금액을 돌려줬다")
    return order
