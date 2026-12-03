"""상품 목록 정의 — HTTP·관리 명령이 같은 정의를 쓴다. `cost` 는 `commerce.cost` 가 없는
사람에게 출력·검색·필터·정렬에서 빠진다(필터·정렬로 쓰면 400 `invalid_filter`)."""

from sandcorp_kit.commerce.models import Product, StockMovement
from sandcorp_kit.core.listing import ListSpec

PRODUCTS = ListSpec(
    Product,
    fields=["name", "description", "status", "cost", "created_at"],
    search=["name", "description"],
    filters={"status": ["exact", "in"], "cost": ["gte", "lte"]},
    sorts=["name", "created_at", "status", "cost"],
    default_sort=["name"],
)

# 재고 변동 장부 — 조정 내역. `commerce.stock` 가 있어야 읽는다(HTTP 길·관리 명령).
STOCK_MOVEMENTS = ListSpec(
    StockMovement,
    fields=["sku", "order", "cause", "delta", "actor", "reason", "dedupe_key", "created_at"],
    search=["reason", "actor"],
    filters={"sku": ["exact", "in"], "order": ["exact"], "cause": ["exact", "in"]},
    sorts=["created_at", "delta", "cause"],
    default_sort=["-created_at"],
)
