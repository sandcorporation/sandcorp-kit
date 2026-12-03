"""관리 화면 — 읽기 전용(추가·변경·삭제 권한 없음).
쓰기는 `catalog` 서비스(HTTP·`kit_commerce`)만 한다."""

from django.apps import apps
from django.contrib import admin

from sandcorp_kit.commerce.models import (
    OptionAxis,
    OptionValue,
    Product,
    Sku,
    SkuValue,
    StockMovement,
)
from sandcorp_kit.core.admin import ReadOnlyAdmin


class ProductAdmin(ReadOnlyAdmin):
    list_display = ("name", "status", "created_at")  # 원가(cost)는 목록에 올리지 않는다
    list_filter = ("status",)
    search_fields = ("name",)
    exclude = ("cost",)


class SkuAdmin(ReadOnlyAdmin):
    list_display = ("name", "product", "price", "stock", "active")
    list_filter = ("active",)


class StockMovementAdmin(ReadOnlyAdmin):
    list_display = ("sku", "cause", "delta", "actor", "reason", "created_at")
    list_filter = ("cause",)


if apps.is_installed("django.contrib.admin"):
    admin.site.register(Product, ProductAdmin)
    admin.site.register(OptionAxis, ReadOnlyAdmin)
    admin.site.register(OptionValue, ReadOnlyAdmin)
    admin.site.register(Sku, SkuAdmin)
    admin.site.register(SkuValue, ReadOnlyAdmin)
    admin.site.register(StockMovement, StockMovementAdmin)
