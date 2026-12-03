"""상품 HTTP — `path("kit/commerce/", include(commerce_urls(<요청 → 주체>)))`.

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
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping

from django.http import HttpRequest, JsonResponse
from django.urls import URLPattern, path
from django.views.decorators.http import require_GET, require_POST

from sandcorp_kit.commerce import catalog, stock
from sandcorp_kit.commerce.lists import PRODUCTS, STOCK_MOVEMENTS
from sandcorp_kit.commerce.models import Product, Sku, StockMovement
from sandcorp_kit.core.errors import InvalidArgs
from sandcorp_kit.core.listing import list_response
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.perm.check import Denied, check, require

PrincipalOf = Callable[[HttpRequest], Principal]
_DUMPS = {"ensure_ascii": False}


def _body(request: HttpRequest) -> dict[str, object]:
    try:
        value = json.loads(request.body or b"{}")
    except ValueError:
        raise InvalidArgs("JSON 본문이 필요하다") from None
    if not isinstance(value, dict):
        raise InvalidArgs("JSON 객체가 필요하다")
    return value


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


def commerce_urls(principal_of: PrincipalOf) -> list[URLPattern]:
    @require_GET
    def product_list(request: HttpRequest) -> JsonResponse:
        who = principal_of(request)
        require(who, catalog.SCOPE_PRODUCT)
        return list_response(PRODUCTS, request, who)

    @require_POST
    def product_create(request: HttpRequest) -> JsonResponse:
        who = principal_of(request)  # 본문보다 먼저 — 로그인 안 한 요청은 401
        require(who, catalog.SCOPE_PRODUCT)  # 스코프 없는 요청은 본문과 무관하게 403
        body = _body(request)
        axes = body.get("axes")
        if axes is not None and not isinstance(axes, list):
            raise InvalidArgs("axes 는 목록", fields={"axes": ["invalid"]})
        product = catalog.create_product(
            who,
            name=body.get("name"),  # type: ignore[arg-type]  # 서비스가 검사한다
            description=str(body.get("description") or ""),
            cost=body.get("cost"),  # type: ignore[arg-type]
            axes=axes,
            price=body.get("price"),  # type: ignore[arg-type]
            stock=body.get("stock", 0),  # type: ignore[arg-type]
        )
        return JsonResponse(product_json(product, who), status=201, json_dumps_params=_DUMPS)

    @require_GET
    def product_detail(request: HttpRequest, product_id: str) -> JsonResponse:
        who = principal_of(request)
        product = catalog.get_product(who, product_id)
        return JsonResponse(product_json(product, who), json_dumps_params=_DUMPS)

    @require_POST
    def product_archive(request: HttpRequest, product_id: str) -> JsonResponse:
        who = principal_of(request)
        product = catalog.archive_product(who, product_id)
        return JsonResponse(product_json(product, who), json_dumps_params=_DUMPS)

    @require_POST
    def product_restore(request: HttpRequest, product_id: str) -> JsonResponse:
        who = principal_of(request)
        product = catalog.restore_product(who, product_id)
        return JsonResponse(product_json(product, who), json_dumps_params=_DUMPS)

    @require_POST
    def sku_create(request: HttpRequest, product_id: str) -> JsonResponse:
        who = principal_of(request)
        require(who, catalog.SCOPE_PRODUCT)
        body = _body(request)
        values = body.get("values")
        if not isinstance(values, Mapping):
            raise InvalidArgs("values 는 {축: 값}", fields={"values": ["invalid"]})
        sku = catalog.create_sku(
            who,
            product_id,
            values={str(k): str(v) for k, v in values.items()},
            price=body.get("price"),  # type: ignore[arg-type]
            stock=body.get("stock", 0),  # type: ignore[arg-type]
        )
        return JsonResponse(sku_json(sku), status=201, json_dumps_params=_DUMPS)

    @require_POST
    def sku_active(request: HttpRequest, sku_id: str) -> JsonResponse:
        who = principal_of(request)
        require(who, catalog.SCOPE_PRODUCT)
        flag = _body(request).get("active")
        if not isinstance(flag, bool):
            raise InvalidArgs("active 는 참·거짓", fields={"active": ["invalid"]})
        return JsonResponse(
            sku_json(catalog.set_sku_active(who, sku_id, flag)), json_dumps_params=_DUMPS
        )

    @require_POST
    def sku_stock(request: HttpRequest, sku_id: str) -> JsonResponse:
        who = principal_of(request)
        require(who, stock.SCOPE_STOCK)
        body = _body(request)
        restock = body.get("restock", False)
        if not isinstance(restock, bool):
            raise InvalidArgs("restock 은 참·거짓", fields={"restock": ["invalid"]})
        movement = stock.adjust_stock(
            who,
            sku_id,
            body.get("delta"),
            reason=body.get("reason"),
            restock=restock,
            dedupe_key=body.get("dedupe_key"),
        )
        return JsonResponse(movement_json(movement), status=201, json_dumps_params=_DUMPS)

    @require_GET
    def stock_movements(request: HttpRequest) -> JsonResponse:
        who = principal_of(request)
        require(who, stock.SCOPE_STOCK)
        return list_response(STOCK_MOVEMENTS, request, who)

    def products(request: HttpRequest) -> JsonResponse:
        return product_create(request) if request.method == "POST" else product_list(request)

    return [
        path("products", products, name="kit-commerce-products"),
        path("products/<str:product_id>", product_detail, name="kit-commerce-product"),
        path("products/<str:product_id>/archive", product_archive, name="kit-commerce-archive"),
        path("products/<str:product_id>/restore", product_restore, name="kit-commerce-restore"),
        path("products/<str:product_id>/skus", sku_create, name="kit-commerce-sku-create"),
        path("skus/<str:sku_id>/active", sku_active, name="kit-commerce-sku-active"),
        path("skus/<str:sku_id>/stock", sku_stock, name="kit-commerce-sku-stock"),
        path("stock-movements", stock_movements, name="kit-commerce-stock-movements"),
    ]
