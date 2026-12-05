"""상품 HTTP(spec/openapi/commerce.yaml, `ninja` extra).

`api.add_router("kit/commerce/", router(<요청 → 주체>))`.

| 길 | 뜻 |
|---|---|
| `GET products` | 상품 목록(`ListSpec`). `cost` 는 `commerce.cost` 가 있어야 보인다 |
| `POST products` | 상품 만들기 → 201(`commerce.product`) |
| `GET products/<id>` | 상품 하나와 옵션 축·SKU |
| `POST products/<id>/archive` · `restore` | 보관·되살리기 |
| `POST products/<id>/skus` | SKU 만들기 `{values: {축: 값}, price, stock}` → 201 |
| `POST skus/<id>/active` | SKU 켜고 끄기 `{active: bool}` |
| `POST skus/<id>/stock` | 재고 조정 `{delta, reason, restock?, dedupe_key?}` → 201 |
| `GET stock-movements` | 재고 변동 장부(`ListSpec`, `commerce.stock`) |
| `GET cart` | 내 장바구니(`commerce.order`) — 줄은 지금 가격으로 계산한 값을 함께 낸다 |
| `POST cart/items` | 담기 `{sku, quantity}` → 201(같은 SKU 는 수량을 더한다) |
| `POST cart/items/<sku>` | 수량 바꾸기 `{quantity}` |
| `DELETE cart/items/<sku>` | 줄 지우기 → 204 |
| `DELETE cart` | 비우기 → 204 |
| `POST cart/checkout` | 장바구니로 주문 만들고 비우기 → 201(주문 `id`·`total`) |
| `GET orders` | 주문 목록(`ListSpec`) — 내 주문, `commerce.order.manage` 는 테넌트 전체 |
| `GET orders/<id>` | 주문 하나와 줄(남의 주문은 404) |
| `POST orders/<id>/cancel` | 결제 대기 주문 취소(주문자 또는 `commerce.order.manage`) |
| `POST orders/<id>/fulfill` | 이행 `paid` → `fulfilled`(`commerce.order.manage`) |
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Annotated, Any

from django.http import HttpRequest
from ninja import Router
from ninja.responses import Status
from pydantic import ConfigDict, Field, WithJsonSchema, field_validator

from sandcorp_kit.commerce import cart, catalog, service, stock
from sandcorp_kit.commerce.lists import ORDERS, PRODUCTS, STOCK_MOVEMENTS
from sandcorp_kit.commerce.models import CartLine, Order, Product, Sku, StockMovement
from sandcorp_kit.commerce.service import SCOPE_ORDER
from sandcorp_kit.core.api import (
    JsonBody,
    KitIn,
    KitOut,
    PrincipalOf,
    errors,
    field_error,
    kit_router,
    list_page,
    object_body,
    seal,
)
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.perm.check import Denied, check, require

# 값 검사는 서비스가 한다(칸 code 도 서비스 것) — 타입은 문서에만 싣는다.
_Text = Annotated[Any, WithJsonSchema({"type": "string"})]
_Amount = Annotated[Any, WithJsonSchema({"type": "integer", "minimum": 0})]
_Quantity = Annotated[Any, WithJsonSchema({"type": "integer", "minimum": 1})]
_Axes = Annotated[
    Any,
    WithJsonSchema(
        {
            "type": "array",
            "maxItems": 3,
            "items": {
                "type": "object",
                "required": ["name", "values"],
                "properties": {
                    "name": {"type": "string"},
                    "values": {"type": "array", "items": {"type": "string"}},
                },
            },
        }
    ),
]
_Values = Annotated[
    Any, WithJsonSchema({"type": "object", "additionalProperties": {"type": "string"}})
]
_Flag = Annotated[Any, WithJsonSchema({"type": "boolean"})]

_DateTime = Annotated[str, Field(json_schema_extra={"format": "date-time"})]
_ProductStatus = Annotated[
    str, WithJsonSchema({"type": "string", "enum": list(Product.Status.values)})
]
_OrderStatus = Annotated[str, WithJsonSchema({"type": "string", "enum": list(Order.Status.values)})]
_Cause = Annotated[
    str, WithJsonSchema({"type": "string", "enum": list(StockMovement.Cause.values)})
]


class KitCommerceProductIn(KitIn):
    model_config = ConfigDict(json_schema_extra={"required": ["name"]})

    name: _Text = None
    description: Annotated[str, WithJsonSchema({"type": "string"})] = ""
    cost: _Amount = None
    price: _Amount = None
    stock: _Amount = 0
    axes: _Axes = None

    @field_validator("description", mode="before")
    @classmethod
    def _as_text(cls, value: object) -> str:
        return str(value or "")

    @field_validator("axes")
    @classmethod
    def _list(cls, value: object) -> object:
        if value is not None and not isinstance(value, list):
            raise field_error("invalid", "axes 는 목록")
        return value


class KitCommerceSkuIn(KitIn):
    model_config = ConfigDict(json_schema_extra={"required": ["values", "price"]})

    values: _Values = Field(default=None, validate_default=True)
    price: _Amount = None
    stock: _Amount = 0

    @field_validator("values")
    @classmethod
    def _mapping(cls, value: object) -> dict[str, str]:
        if not isinstance(value, Mapping):
            raise field_error("invalid", "values 는 {축: 값}")
        return {str(k): str(v) for k, v in value.items()}


class KitCommerceSkuActiveIn(KitIn):
    model_config = ConfigDict(json_schema_extra={"required": ["active"]})

    active: _Flag = Field(default=None, validate_default=True)

    @field_validator("active")
    @classmethod
    def _boolean(cls, value: object) -> object:
        if not isinstance(value, bool):
            raise field_error("invalid", "active 는 참·거짓")
        return value


class KitCommerceStockIn(KitIn):
    model_config = ConfigDict(json_schema_extra={"required": ["delta", "reason"]})

    delta: Annotated[Any, WithJsonSchema({"type": "integer"})] = None
    reason: Annotated[Any, WithJsonSchema({"type": "string", "minLength": 1, "maxLength": 200})] = (
        None
    )
    restock: _Flag = False
    dedupe_key: Annotated[
        Any, WithJsonSchema({"type": "string", "minLength": 1, "maxLength": 191})
    ] = None

    @field_validator("restock")
    @classmethod
    def _boolean(cls, value: object) -> object:
        if not isinstance(value, bool):
            raise field_error("invalid", "restock 은 참·거짓")
        return value


class KitCommerceCartAddIn(KitIn):
    model_config = ConfigDict(json_schema_extra={"required": ["sku", "quantity"]})

    sku: _Text = None
    quantity: _Quantity = None


class KitCommerceQuantityIn(KitIn):
    model_config = ConfigDict(json_schema_extra={"required": ["quantity"]})

    quantity: _Quantity = None


class KitCommerceSku(KitOut):
    id: str
    name: str
    price: int
    stock: int
    active: bool


class KitCommerceAxis(KitOut):
    name: str
    values: list[str]


class KitCommerceProduct(KitOut):
    id: str
    name: str
    description: str
    status: _ProductStatus
    created_at: _DateTime
    axes: list[KitCommerceAxis]
    skus: list[KitCommerceSku]
    cost: int | None = None  # `commerce.cost` 가 없으면 키째 빠진다


class KitCommerceProductRow(KitOut):
    id: str
    name: str
    description: str
    status: _ProductStatus
    created_at: _DateTime
    cost: int | None = None  # `commerce.cost` 가 없으면 키째 빠진다


class KitCommerceProductPage(KitOut):
    items: list[KitCommerceProductRow]
    total: int
    page: int
    page_size: int


class KitCommerceMovement(KitOut):
    id: str
    sku: str
    order: str | None
    cause: _Cause
    delta: int
    actor: str
    reason: str
    created_at: _DateTime


class KitCommerceMovementRow(KitCommerceMovement):
    dedupe_key: str


class KitCommerceMovementPage(KitOut):
    items: list[KitCommerceMovementRow]
    total: int
    page: int
    page_size: int


class KitCommerceCartLine(KitOut):
    sku: str
    product: str
    option: str
    unit_price: int
    quantity: int
    amount: int
    available: bool


class KitCommerceCart(KitOut):
    lines: list[KitCommerceCartLine]
    total: int


class KitCommerceOrder(KitOut):
    id: str
    status: _OrderStatus
    total: int
    currency: str


class KitCommerceOrderLine(KitOut):
    sku: str
    product: str
    option: str
    unit_price: int
    quantity: int


class KitCommerceOrderDetail(KitCommerceOrder):
    buyer: str
    payment: str | None
    created_at: _DateTime
    lines: list[KitCommerceOrderLine]


class KitCommerceOrderRow(KitCommerceOrder):
    buyer_id: str
    payment_id: str | None
    created_at: _DateTime


class KitCommerceOrderPage(KitOut):
    items: list[KitCommerceOrderRow]
    total: int
    page: int
    page_size: int


def sku_json(sku: Sku) -> dict[str, object]:
    return {
        "id": sku.pk,
        "name": sku.name,
        "price": sku.price,
        "stock": sku.stock,
        "active": sku.active,
    }


def movement_json(movement: StockMovement) -> dict[str, object]:
    return {
        "id": movement.pk,
        "sku": movement.sku_id,
        "order": movement.order_id,
        "cause": movement.cause,
        "delta": movement.delta,
        "actor": movement.actor,
        "reason": movement.reason,
        "created_at": movement.created_at.isoformat(),
    }


def cart_line_json(line: CartLine) -> dict[str, object]:
    sku = line.sku
    return {
        "sku": sku.pk,
        "product": sku.product.name,
        "option": sku.name,
        "unit_price": sku.price,
        "quantity": line.quantity,
        "amount": sku.price * line.quantity,
        "available": sku.active and sku.product.status == "active",
    }


def cart_json(lines: list[CartLine]) -> dict[str, object]:
    items = [cart_line_json(line) for line in lines]
    return {"lines": items, "total": sum(int(str(item["amount"])) for item in items)}


def order_json(order: Order) -> dict[str, object]:
    return {
        "id": order.pk,
        "status": order.status,
        "total": order.total,
        "currency": order.currency,
    }


def order_detail_json(order: Order) -> dict[str, object]:
    body = order_json(order)
    body["buyer"] = order.buyer_id
    body["payment"] = order.payment_id
    body["created_at"] = order.created_at.isoformat()
    body["lines"] = [
        {
            "sku": line.sku_id,
            "product": line.product_name,
            "option": line.option_name,
            "unit_price": line.unit_price,
            "quantity": line.quantity,
        }
        for line in order.lines.order_by("id")
    ]
    return body


def product_json(product: Product, principal: Principal) -> dict[str, object]:
    body: dict[str, object] = {
        "id": product.pk,
        "name": product.name,
        "description": product.description,
        "status": product.status,
        "created_at": product.created_at.isoformat(),
        "axes": [
            {"name": axis.name, "values": [value.name for value in axis.values.order_by("name")]}
            for axis in product.axes.order_by("position")
        ],
        "skus": [sku_json(sku) for sku in product.skus.order_by("name")],
    }
    if not isinstance(check(principal, "commerce.cost"), Denied):
        body["cost"] = product.cost
    return body


def router(principal_of: PrincipalOf) -> Router:
    routes = kit_router("kit-commerce")

    def who(request: HttpRequest) -> Principal:
        return request.auth  # type: ignore[attr-defined, no-any-return]  # `auth` 결과

    def scoped(scope: str) -> Callable[[HttpRequest], Principal]:
        """본문보다 먼저 — 로그인 안 한 요청은 401, 스코프 없는 요청은 본문과 무관하게 403."""

        def authorize(request: HttpRequest) -> Principal:
            principal = principal_of(request)
            require(principal, scope)
            return principal

        return authorize

    def reader(request: HttpRequest) -> Principal:
        principal = principal_of(request)
        catalog.require_read(principal)
        return principal

    product_writer = scoped(catalog.SCOPE_PRODUCT)
    stock_keeper = scoped(stock.SCOPE_STOCK)
    buyer = scoped(SCOPE_ORDER)

    @routes.get(
        "products",
        auth=reader,
        throttle=[],
        response={200: KitCommerceProductPage, **errors(400, 401, 403)},
        operation_id="listProducts",
        url_name="kit-commerce-products",
        summary="상품 목록",
    )
    def product_list(request: HttpRequest) -> dict[str, object]:
        # 질의는 목록 규약(`PRODUCTS`)의 동적 문법이라 서비스 파서가 읽는다.
        return list_page(PRODUCTS, request, who(request))

    @routes.post(
        "products",
        auth=product_writer,
        throttle=[],
        response={201: KitCommerceProduct, **errors(400, 401, 403)},
        operation_id="createProduct",
        url_name="kit-commerce-products",
        summary="상품 만들기",
    )
    def product_create(
        request: HttpRequest, payload: JsonBody[KitCommerceProductIn] = object_body()
    ) -> Status[dict[str, object]]:
        product = catalog.create_product(
            who(request),
            name=payload.name,
            description=payload.description,
            cost=payload.cost,
            axes=payload.axes,
            price=payload.price,
            stock=payload.stock,
        )
        return Status(201, product_json(product, who(request)))

    @routes.get(
        "products/{product_id}",
        auth=principal_of,
        throttle=[],
        response={200: KitCommerceProduct, **errors(401, 403, 404)},
        operation_id="getProduct",
        url_name="kit-commerce-product",
        summary="상품 하나(축·SKU 포함)",
    )
    def product_detail(request: HttpRequest, product_id: str) -> dict[str, object]:
        return product_json(catalog.get_product(who(request), product_id), who(request))

    @routes.post(
        "products/{product_id}/archive",
        auth=principal_of,
        throttle=[],
        response={200: KitCommerceProduct, **errors(401, 403, 404)},
        operation_id="archiveProduct",
        url_name="kit-commerce-archive",
        summary="상품 보관 — 주문을 받지 않는다",
    )
    def product_archive(request: HttpRequest, product_id: str) -> dict[str, object]:
        return product_json(catalog.archive_product(who(request), product_id), who(request))

    @routes.post(
        "products/{product_id}/restore",
        auth=principal_of,
        throttle=[],
        response={200: KitCommerceProduct, **errors(401, 403, 404)},
        operation_id="restoreProduct",
        url_name="kit-commerce-restore",
        summary="보관 해제",
    )
    def product_restore(request: HttpRequest, product_id: str) -> dict[str, object]:
        return product_json(catalog.restore_product(who(request), product_id), who(request))

    @routes.post(
        "products/{product_id}/skus",
        auth=product_writer,
        throttle=[],
        response={201: KitCommerceSku, **errors(400, 401, 403, 404)},
        operation_id="createSku",
        url_name="kit-commerce-sku-create",
        summary="SKU 만들기(옵션 조합 하나)",
    )
    def sku_create(
        request: HttpRequest,
        product_id: str,
        payload: JsonBody[KitCommerceSkuIn] = object_body(),
    ) -> Status[dict[str, object]]:
        sku = catalog.create_sku(
            who(request),
            product_id,
            values=payload.values,
            price=payload.price,
            stock=payload.stock,
        )
        return Status(201, sku_json(sku))

    @routes.post(
        "skus/{sku_id}/active",
        auth=product_writer,
        throttle=[],
        response={200: KitCommerceSku, **errors(400, 401, 403, 404)},
        operation_id="setSkuActive",
        url_name="kit-commerce-sku-active",
        summary="SKU 켜고 끄기 — 꺼진 SKU 는 주문을 받지 않는다",
    )
    def sku_active(
        request: HttpRequest,
        sku_id: str,
        payload: JsonBody[KitCommerceSkuActiveIn] = object_body(),
    ) -> dict[str, object]:
        return sku_json(catalog.set_sku_active(who(request), sku_id, payload.active))

    @routes.post(
        "skus/{sku_id}/stock",
        auth=stock_keeper,
        throttle=[],
        response={201: KitCommerceMovement, **errors(400, 401, 403, 404, 409)},
        operation_id="adjustStock",
        url_name="kit-commerce-sku-stock",
        summary="재고 조정 — 변동 장부에 한 줄을 남긴다",
    )
    def sku_stock(
        request: HttpRequest,
        sku_id: str,
        payload: JsonBody[KitCommerceStockIn] = object_body(),
    ) -> Status[dict[str, object]]:
        movement = stock.adjust_stock(
            who(request),
            sku_id,
            payload.delta,
            reason=payload.reason,
            restock=payload.restock,
            dedupe_key=payload.dedupe_key,
        )
        return Status(201, movement_json(movement))

    @routes.get(
        "stock-movements",
        auth=stock_keeper,
        throttle=[],
        response={200: KitCommerceMovementPage, **errors(400, 401, 403)},
        operation_id="listStockMovements",
        url_name="kit-commerce-stock-movements",
        summary="변동 장부 목록",
    )
    def stock_movements(request: HttpRequest) -> dict[str, object]:
        return list_page(STOCK_MOVEMENTS, request, who(request))

    @routes.get(
        "cart",
        auth=principal_of,
        throttle=[],
        response={200: KitCommerceCart, **errors(401, 403)},
        operation_id="getCart",
        url_name="kit-commerce-cart",
        summary="내 장바구니",
    )
    def cart_view(request: HttpRequest) -> dict[str, object]:
        return cart_json(cart.lines_of(who(request)))

    @routes.delete(
        "cart",
        auth=buyer,
        throttle=[],
        response={204: None, **errors(401, 403)},
        operation_id="clearCart",
        url_name="kit-commerce-cart",
        summary="장바구니 비우기",
    )
    def cart_clear(request: HttpRequest) -> Status[None]:
        cart.clear(who(request))
        return Status(204, None)

    @routes.post(
        "cart/items",
        auth=buyer,
        throttle=[],
        response={201: KitCommerceCart, **errors(400, 401, 403, 404)},
        operation_id="addCartItem",
        url_name="kit-commerce-cart-add",
        summary="담기 — 이미 있는 SKU 면 수량을 더한다",
    )
    def cart_add(
        request: HttpRequest, payload: JsonBody[KitCommerceCartAddIn] = object_body()
    ) -> Status[dict[str, object]]:
        cart.add_item(who(request), payload.sku, payload.quantity)
        return Status(201, cart_json(cart.lines_of(who(request))))

    @routes.post(
        "cart/items/{sku_id}",
        auth=buyer,
        throttle=[],
        response={200: KitCommerceCart, **errors(400, 401, 403, 404)},
        operation_id="setCartItemQuantity",
        url_name="kit-commerce-cart-item",
        summary="수량 바꾸기",
    )
    def cart_set(
        request: HttpRequest,
        sku_id: str,
        payload: JsonBody[KitCommerceQuantityIn] = object_body(),
    ) -> dict[str, object]:
        cart.set_quantity(who(request), sku_id, payload.quantity)
        return cart_json(cart.lines_of(who(request)))

    @routes.delete(
        "cart/items/{sku_id}",
        auth=buyer,
        throttle=[],
        response={204: None, **errors(401, 403, 404)},
        operation_id="removeCartItem",
        url_name="kit-commerce-cart-item",
        summary="줄 지우기",
    )
    def cart_remove(request: HttpRequest, sku_id: str) -> Status[None]:
        cart.remove_item(who(request), sku_id)
        return Status(204, None)

    @routes.post(
        "cart/checkout",
        auth=principal_of,
        throttle=[],
        response={201: KitCommerceOrder, **errors(400, 401, 403)},
        operation_id="checkoutCart",
        url_name="kit-commerce-cart-checkout",
        summary="주문하기 — 주문을 만들고 장바구니를 비운다",
    )
    def cart_checkout(request: HttpRequest) -> Status[dict[str, object]]:
        return Status(201, order_json(cart.checkout(who(request))))

    @routes.get(
        "orders",
        auth=principal_of,
        throttle=[],
        response={200: KitCommerceOrderPage, **errors(400, 401, 403)},
        operation_id="listOrders",
        url_name="kit-commerce-orders",
        summary="주문 목록",
    )
    def order_list(request: HttpRequest) -> dict[str, object]:
        return list_page(ORDERS, request, who(request), service.orders_of(who(request)))

    @routes.get(
        "orders/{order_id}",
        auth=principal_of,
        throttle=[],
        response={200: KitCommerceOrderDetail, **errors(401, 403, 404)},
        operation_id="getOrder",
        url_name="kit-commerce-order",
        summary="주문 하나 — 줄 포함",
    )
    def order_detail(request: HttpRequest, order_id: str) -> dict[str, object]:
        return order_detail_json(service.get_order(who(request), order_id))

    @routes.post(
        "orders/{order_id}/cancel",
        auth=principal_of,
        throttle=[],
        response={200: KitCommerceOrder, **errors(401, 403, 404, 409)},
        operation_id="cancelOrder",
        url_name="kit-commerce-order-cancel",
        summary="결제 대기 주문 취소",
    )
    def order_cancel(request: HttpRequest, order_id: str) -> dict[str, object]:
        return order_json(service.cancel(who(request), order_id))

    @routes.post(
        "orders/{order_id}/fulfill",
        auth=principal_of,
        throttle=[],
        response={200: KitCommerceOrder, **errors(401, 403, 404, 409)},
        operation_id="fulfillOrder",
        url_name="kit-commerce-order-fulfill",
        summary="결제된 주문 이행",
    )
    def order_fulfill(request: HttpRequest, order_id: str) -> dict[str, object]:
        return order_json(service.fulfill(who(request), order_id))

    return seal(routes)
