"""장바구니 — 로그인한 사용자 한 명에 테넌트당 하나. 줄은 SKU 로 가리키므로 남의 줄은 닿지 않는다.

가격·재고는 담을 때 보지 않는다(재고를 잡지 않는다). `checkout` 은 `create_order` 를 그대로
부르고, 주문 만들기와 장바구니 비우기가 한 트랜잭션이라 주문이 거부되면 장바구니는 그대로다."""

from __future__ import annotations

from django.db import IntegrityError, transaction

from sandcorp_kit.commerce.models import Cart, CartLine, Order, Sku
from sandcorp_kit.commerce.service import SCOPE_ORDER, create_order, owner_of
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.errors import NotFound, Rejected
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.core.scoped import get_scoped
from sandcorp_kit.perm.check import require

MAX_QUANTITY = 2_147_483_647  # PositiveIntegerField 의 끝


def _quantity(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 < value <= MAX_QUANTITY:
        raise Rejected.at("quantity", "invalid_quantity", "수량은 1 이상의 정수다")
    return value


def _sku(sku_id: object) -> Sku:
    if not isinstance(sku_id, str) or not sku_id:
        raise Rejected.at("sku", "required", "SKU 가 없다")
    try:
        return get_scoped(Sku, sku_id)
    except Sku.DoesNotExist:
        raise NotFound("SKU 가 없다") from None


def _available(sku: Sku) -> None:
    if not sku.active or sku.product.status != "active":
        raise Rejected.at("sku", "sku_unavailable", "살 수 없는 상품이다")


def _cart(principal: Principal) -> Cart | None:
    return Cart.objects.filter(owner_id=owner_of(principal)).first()


def _cart_or_create(principal: Principal) -> Cart:
    cart = _cart(principal)
    if cart is not None:
        return cart
    try:
        with transaction.atomic():
            return Cart.objects.create(owner_id=owner_of(principal), created_at=now())
    except IntegrityError:  # 같은 사용자의 동시 요청이 먼저 만들었다
        cart = _cart(principal)
        if cart is None:
            raise
        return cart


def _locked(cart: Cart) -> Cart:
    """장바구니 행을 잠근다 — `add_item` 과 `checkout` 이 같은 행에서 직렬화된다. 잠금 읽기라
    MySQL REPEATABLE READ 의 첫 스냅샷이 아니라 지금 값을 본다."""
    return Cart.objects.select_for_update().get(pk=cart.pk)  # check_tenancy: allow — 같은 행 재조회


def lines_of(principal: Principal) -> list[CartLine]:
    """내 장바구니 줄(담은 순서). 장바구니가 없으면 빈 목록."""
    require(principal, SCOPE_ORDER)
    cart = _cart(principal)
    if cart is None:
        return []
    return list(cart.lines.select_related("sku__product").order_by("created_at", "id"))


def add_item(principal: Principal, sku_id: object, quantity: object) -> CartLine:
    """담는다 — 이미 있는 SKU 면 수량을 더한다. 살 수 없는 SKU 는 못 담는다(재고는 안 본다)."""
    require(principal, SCOPE_ORDER)
    added = _quantity(quantity)
    sku = _sku(sku_id)
    _available(sku)
    with transaction.atomic():
        cart = _locked(_cart_or_create(principal))
        line: CartLine | None = cart.lines.select_for_update().filter(sku=sku).first()
        if line is None:
            line = CartLine(cart=cart, sku=sku, quantity=added, created_at=now())
        else:
            line.quantity = _quantity(line.quantity + added)
        line.save()
    return line


def set_quantity(principal: Principal, sku_id: object, quantity: object) -> CartLine:
    """수량을 바꾼다 — 줄이 없으면 `NotFound`."""
    require(principal, SCOPE_ORDER)
    wanted = _quantity(quantity)
    line = _line(principal, sku_id)
    line.quantity = wanted
    line.save(update_fields=["quantity"])
    return line


def remove_item(principal: Principal, sku_id: object) -> None:
    require(principal, SCOPE_ORDER)
    _line(principal, sku_id).delete()


def clear(principal: Principal) -> int:
    """비운다 — 지운 줄 수."""
    require(principal, SCOPE_ORDER)
    cart = _cart(principal)
    if cart is None:
        return 0
    deleted, _ = cart.lines.all().delete()
    return deleted


def checkout(principal: Principal) -> Order:
    """장바구니로 주문을 만들고 비운다 — 가격은 이때의 SKU 가격. 한 트랜잭션이라 주문이
    거부(재고 부족·판매 중지 등)되면 장바구니는 그대로다. 빈 장바구니는 `empty_cart`."""
    require(principal, SCOPE_ORDER)
    with transaction.atomic():
        found = _cart(principal)
        cart = None if found is None else _locked(found)  # 담기와 같은 잠금 — 둘이 줄을 선다
        lines = (
            []
            if cart is None
            else list(cart.lines.select_for_update().order_by("created_at", "id"))
        )
        if cart is None or not lines:
            raise Rejected.at("lines", "empty_cart", "장바구니가 비었다")
        order = create_order(
            principal, [{"sku": line.sku_id, "quantity": line.quantity} for line in lines]
        )
        # 읽은 줄만 지운다 — 잠금이 담기를 막지만, 읽지 않은 줄은 어떤 경로로도 지우지 않는다
        cart.lines.filter(pk__in=[line.pk for line in lines]).delete()
    return order


def _line(principal: Principal, sku_id: object) -> CartLine:
    if not isinstance(sku_id, str) or not sku_id:
        raise Rejected.at("sku", "required", "SKU 가 없다")
    cart = _cart(principal)
    line = None if cart is None else cart.lines.filter(sku_id=sku_id).first()
    if line is None:
        raise NotFound("장바구니에 없는 상품이다")
    return line
