"""M9 주문 해석기 — `order_ref = "ord:<주문 id>"`. 금액은 서버가 저장한 주문 합계다."""

from __future__ import annotations

from sandcorp_kit.commerce.models import Order, OrderLine
from sandcorp_kit.commerce.service import ORDER_KIND, SCOPE_MANAGE, SCOPE_ORDER, owner_of
from sandcorp_kit.core.errors import NotFound, NotPermitted
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.core.scoped import get_scoped
from sandcorp_kit.payments.errors import OrderNotPayable
from sandcorp_kit.payments.orders import Order as Payable
from sandcorp_kit.payments.orders import order_resolver
from sandcorp_kit.perm.check import require

NAME_LIMIT = 100


@order_resolver(ORDER_KIND)
def resolve_order(principal: Principal, ident: str) -> Payable:
    """주문 소유자(또는 `commerce.order.manage`)만, 결제 대기 주문만 결제할 수 있다."""
    require(principal, SCOPE_ORDER)
    try:
        order = get_scoped(Order, ident)
    except Order.DoesNotExist:
        raise NotFound("주문이 없다") from None
    if order.buyer_id != owner_of(principal) and SCOPE_MANAGE not in principal.scopes:
        raise NotPermitted("내 주문이 아니다")
    if order.status != Order.Status.PENDING_PAYMENT:
        raise OrderNotPayable("결제할 수 없는 주문이다")
    lines = list(OrderLine.objects.filter(order=order).order_by("id"))
    name = lines[0].product_name if lines else ""
    if len(lines) > 1:
        name = f"{name} 외 {len(lines) - 1}건"
    return Payable(amount=order.total, name=name[:NAME_LIMIT], currency=order.currency)
