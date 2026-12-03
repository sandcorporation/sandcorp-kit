"""상품·옵션·SKU 서비스(spec/modules/commerce.md 「상품과 SKU」).

옵션 축은 상품을 만들 때 정한다(상품당 최대 3). SKU 는 축마다 값 하나를 고른 조합이고, 같은 조합은
한 번만 만든다 — 서비스가 먼저 거부하고, 동시 생성 경합은 DB 유일 제약이 막아 같은 거부로 바꾼다.
옵션 없는 상품은 조합 키가 빈 SKU 하나가 자동으로 생긴다."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from django.apps import apps
from django.db import IntegrityError, transaction

from sandcorp_kit.commerce import channel
from sandcorp_kit.commerce.models import OptionAxis, OptionValue, Product, Sku, SkuValue
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.errors import NotFound, Rejected
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.core.scoped import get_scoped
from sandcorp_kit.perm.check import Allowed, check, require

SCOPE_PRODUCT = "commerce.product"
SCOPE_BUY = "commerce.order"  # 구매자 — 상품을 읽기만 한다(service.SCOPE_ORDER 와 같은 값)
KEY_SEPARATOR = "/"
# 지원 DB 칼럼(부호 있는 64비트 정수)에 들어가는 상한 — 이보다 큰 값은 DB 오류가 아니라 입력 오류다
MONEY_MAX = 2**63 - 1
# 주문 합계(단가 × 수량 합)가 칼럼을 넘지 않도록 단가는 이보다 작게 둔다
PRICE_MAX = 10**12
STOCK_MAX = 10**9
SKU_NAME_LIMIT = 200


def _guard(principal: Principal) -> None:
    """관리 명령의 `system` 주체(`core.ops.system_principal`)는 스코프 없이 통과한다 —
    HTTP·MCP 주체는 `system` 이 될 수 없다. 그 밖에는 `commerce.product` 스코프가 있어야 한다."""
    if principal.kind != "system":
        require(principal, SCOPE_PRODUCT)


def require_read(principal: Principal) -> None:
    """상품 읽기 — `commerce.product`(관리) 또는 `commerce.order`(구매자). 변경은 `_guard`."""
    if principal.kind == "system":
        return
    if isinstance(check(principal, SCOPE_PRODUCT), Allowed):
        return
    require(principal, SCOPE_BUY)


def _audit(action: str, product: Product, changes: Mapping[str, tuple[object, object]]) -> None:
    if not apps.is_installed("sandcorp_kit.audit"):
        return
    from sandcorp_kit.audit.record import jsonable, record_change

    record_change(
        action,
        target_type="product",
        target_id=product.pk,
        changes={name: (jsonable(a), jsonable(b)) for name, (a, b) in changes.items()},
    )


def _text(path: str, value: object, *, limit: int) -> str:
    if not isinstance(value, str) or not value.strip():
        raise Rejected.at(path, "required", "비어 있을 수 없다")
    if len(value) > limit:
        raise Rejected.at(path, "too_long", f"{limit}자 이하여야 한다")
    return value.strip()


def _money(
    path: str, value: object, *, allow_none: bool = False, limit: int = MONEY_MAX
) -> int | None:
    if value is None and allow_none:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise Rejected.at(path, "invalid_amount", "0 이상의 정수여야 한다")
    if value > limit:
        raise Rejected.at(path, "too_large", f"{limit} 이하여야 한다")
    return value


def _axes(axes: Sequence[Mapping[str, object]] | None) -> list[tuple[str, list[str]]]:
    parsed: list[tuple[str, list[str]]] = []
    if len(axes or []) > OptionAxis.MAX_PER_PRODUCT:
        raise Rejected.at("axes", "too_many_axes", "옵션 축은 상품당 3개까지다")
    for index, axis in enumerate(axes or []):
        if not isinstance(axis, Mapping):
            raise Rejected.at(
                f"axes.{index}", "invalid", "옵션 축은 이름과 값 목록을 가진 객체여야 한다"
            )
        name = _text(f"axes.{index}.name", axis.get("name"), limit=100)
        raw = axis.get("values")
        if not isinstance(raw, Sequence) or isinstance(raw, str) or not raw:
            raise Rejected.at(f"axes.{index}.values", "required", "옵션 값이 없다")
        values = [_text(f"axes.{index}.values.{n}", v, limit=100) for n, v in enumerate(raw)]
        if len(set(values)) != len(values):
            raise Rejected.at(f"axes.{index}.values", "duplicate", "같은 옵션 값이 겹친다")
        if any(name == other for other, _ in parsed):
            raise Rejected.at(f"axes.{index}.name", "duplicate", "같은 옵션 축이 겹친다")
        parsed.append((name, values))
    return parsed


def create_product(
    principal: Principal,
    *,
    name: str,
    description: str = "",
    cost: int | None = None,
    axes: Sequence[Mapping[str, object]] | None = None,
    price: int | None = None,
    stock: int = 0,
) -> Product:
    """상품을 만든다. 옵션 축이 없으면 `price`·`stock` 으로 SKU 하나를 자동으로 만든다."""
    _guard(principal)
    title = _text("name", name, limit=200)
    parsed = _axes(axes)
    cost_value = _money("cost", cost, allow_none=True, limit=PRICE_MAX)
    unit = count = 0
    if not parsed:
        unit = _money("price", price, limit=PRICE_MAX) or 0
        count = _money("stock", stock, limit=STOCK_MAX) or 0
    with transaction.atomic():
        product = Product(name=title, description=description, cost=cost_value, created_at=now())
        product.save(force_insert=True)
        for position, (axis_name, values) in enumerate(parsed):
            axis = OptionAxis(product=product, name=axis_name, position=position)
            axis.save(force_insert=True)
            for value_name in values:
                OptionValue(axis=axis, name=value_name).save(force_insert=True)
        if not parsed:
            Sku(product=product, name=title, price=unit, stock=count, combo_key="").save(
                force_insert=True
            )
        channel.enqueue_product(product.pk)
        _audit("commerce.product.created", product, {"status": (None, product.status)})
    return product


def get_product(principal: Principal, product_id: str) -> Product:
    require_read(principal)
    return _load(product_id)


def _load(product_id: str) -> Product:
    try:
        return get_scoped(Product, product_id)
    except Product.DoesNotExist:
        raise NotFound("상품이 없다") from None


def create_sku(
    principal: Principal,
    product_id: str,
    *,
    values: Mapping[str, str],
    price: int,
    stock: int = 0,
) -> Sku:
    """옵션 있는 상품의 SKU 를 만든다.

    `values` 는 `{축 이름: 값 이름}` 이고 모든 축에서 하나씩 고른다."""
    _guard(principal)
    unit = _money("price", price, limit=PRICE_MAX)
    count = _money("stock", stock, limit=STOCK_MAX)
    assert unit is not None and count is not None
    product = _load(product_id)
    axes = list(product.axes.order_by("position"))
    if not axes:
        raise Rejected.at("values", "no_options", "옵션이 없는 상품은 SKU 가 하나뿐이다")
    if set(values) != {axis.name for axis in axes}:
        raise Rejected.at("values", "axes_mismatch", "모든 옵션 축에서 값을 하나씩 골라야 한다")
    picked: list[OptionValue] = []
    for axis in axes:
        try:
            picked.append(axis.values.get(name=values[axis.name]))
        except OptionValue.DoesNotExist:
            raise Rejected.at(f"values.{axis.name}", "unknown_value", "없는 옵션 값이다") from None
    key = KEY_SEPARATOR.join(value.pk for value in picked)
    label = " / ".join(value.name for value in picked)
    if len(label) > SKU_NAME_LIMIT:
        raise Rejected.at(
            "values", "name_too_long", f"옵션 값을 이은 이름이 {SKU_NAME_LIMIT}자를 넘는다"
        )
    if Sku.objects.filter(product=product, combo_key=key).exists():
        raise Rejected.at("values", "duplicate_combination", "이미 있는 옵션 조합이다")
    try:
        with transaction.atomic():
            sku = Sku(product=product, name=label, price=unit, stock=count, combo_key=key)
            sku.save(force_insert=True)
            for value in picked:
                SkuValue(sku=sku, value=value).save(force_insert=True)
            channel.enqueue_product(product.pk)
    except IntegrityError:
        raise Rejected.at("values", "duplicate_combination", "이미 있는 옵션 조합이다") from None
    return sku


def archive_product(principal: Principal, product_id: str) -> Product:
    """상품을 보관한다 — 보관된 상품은 주문을 받지 않는다."""
    return _set_status(principal, product_id, Product.Status.ARCHIVED)


def restore_product(principal: Principal, product_id: str) -> Product:
    return _set_status(principal, product_id, Product.Status.ACTIVE)


def _set_status(principal: Principal, product_id: str, status: str) -> Product:
    _guard(principal)
    with transaction.atomic():
        product = _load(product_id)
        before = product.status
        if before != status:
            product.status = status
            product.save(update_fields=["status"])
            channel.enqueue_product(product.pk)
            _audit("commerce.product.status", product, {"status": (before, status)})
    return product


def set_sku_active(principal: Principal, sku_id: str, active: bool) -> Sku:
    """SKU 를 켜고 끈다 — 꺼진 SKU 는 주문을 받지 않는다."""
    _guard(principal)
    with transaction.atomic():
        try:
            sku = get_scoped(Sku, sku_id)
        except Sku.DoesNotExist:
            raise NotFound("SKU 가 없다") from None
        before = sku.active
        if before != active:
            sku.active = active
            sku.save(update_fields=["active"])
            channel.enqueue_product(sku.product_id)
            _audit("commerce.sku.active", sku.product, {f"sku:{sku.pk}": (before, active)})
    return sku
