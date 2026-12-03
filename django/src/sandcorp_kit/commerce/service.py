"""주문 서비스(spec/modules/commerce.md) — 주문 만들기와 상태 전이표.

`Order.status` 는 `COMMERCE` 전이표로만 쓴다(조건부 UPDATE). 사건·감사는 이 모듈의 함수가 업무
쓰기와 같은 트랜잭션에서 낸다. 결제 승인 사건을 받는 쪽은 `subscribers.py` 다."""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence

from django.apps import apps
from django.db import transaction
from django.db.models import Q

from sandcorp_kit.commerce.models import Order, OrderLine, Sku
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.errors import Rejected
from sandcorp_kit.core.events import declare_event, emit
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.core.transitions import DONE, OPEN, Edge, StateMachine
from sandcorp_kit.perm.check import require

CURRENCY = "KRW"
SCOPE_ORDER = "commerce.order"
SCOPE_MANAGE = "commerce.order.manage"
ORDER_KIND = "ord"  # order_ref = "ord:<주문 id>"

ORDER_CREATED = declare_event("commerce.order.created")
ORDER_PAID = declare_event("commerce.order.paid")
ORDER_OVERSOLD = declare_event("commerce.order.oversold")
ORDER_LATE_PAID = declare_event("commerce.order.late_paid")
ORDER_FULFILLED = declare_event("commerce.order.fulfilled")
ORDER_CANCELLED = declare_event("commerce.order.cancelled")
ORDER_REFUNDED = declare_event("commerce.order.refunded")

_UNBOUND = Q(payment_id__isnull=True)

COMMERCE = StateMachine(
    Order,
    kinds={
        "pending_payment": OPEN,
        "paid": OPEN,
        "refund_required": OPEN,
        "cancelled": OPEN,
        "fulfilled": DONE,
        "refunded": DONE,
    },
    initial=["pending_payment"],
    edges={
        "pay": Edge(["pending_payment"], "paid", where=_UNBOUND),
        "oversold": Edge(["pending_payment"], "refund_required", where=_UNBOUND),
        "late_pay": Edge(["cancelled"], "refund_required", where=_UNBOUND),
        "cancel": Edge(["pending_payment"], "cancelled"),
        "fulfill": Edge(["paid"], "fulfilled"),
        "refund": Edge(["paid", "refund_required"], "refunded"),
    },
)

ops_log = logging.getLogger("sandcorp_kit.ops")


def owner_of(principal: Principal) -> str:
    return principal.user_id or principal.sub


def record(
    action: str,
    order: Order,
    changes: Mapping[str, tuple[object, object]],
    meta: Mapping[str, object] | None = None,
) -> None:
    """업무 감사 — 업무 쓰기와 같은 트랜잭션. 감사 앱이 없는 구성에서는 건너뛴다."""
    if not apps.is_installed("sandcorp_kit.audit"):
        return
    from sandcorp_kit.audit.record import jsonable, record_change

    record_change(
        action,
        target_type="order",
        target_id=order.pk,
        changes={name: (jsonable(a), jsonable(b)) for name, (a, b) in changes.items()},
        meta=None if meta is None else {k: jsonable(v) for k, v in meta.items()},
    )


def alert(action: str, order: Order, **meta: object) -> None:
    """운영 알림 — 감사 행 + `sandcorp_kit.ops` 로그. 업무 쓰기와 같은 트랜잭션에 쓰고 올리지
    않는다(알림이 모자라도 결제 사건 처리가 멈추지 않는다)."""
    ops_log.warning(
        "commerce %s order=%s status=%s %s",
        action,
        order.pk,
        order.status,
        " ".join(f"{key}={value}" for key, value in sorted(meta.items())),
    )
    try:
        with transaction.atomic():
            record(action, order, {"status": (order.status, order.status)}, meta)
    except Exception:
        ops_log.exception("commerce %s 감사 기록 실패 order=%s", action, order.pk)


def _quantity(index: int, value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise Rejected.at(f"lines.{index}.quantity", "invalid_quantity", "수량은 1 이상의 정수다")
    return value


def _merge(lines: Sequence[Mapping[str, object]]) -> dict[str, int]:
    """같은 SKU 줄은 하나로 합친다(처음 나온 순서)."""
    if not lines:
        raise Rejected.at("lines", "required", "주문 줄이 없다")
    merged: dict[str, int] = {}
    for index, line in enumerate(lines):
        sku = line.get("sku")
        if not isinstance(sku, str) or not sku:
            raise Rejected.at(f"lines.{index}.sku", "required", "SKU 가 없다")
        merged[sku] = merged.get(sku, 0) + _quantity(index, line.get("quantity"))
    return merged


def create_order(
    principal: Principal,
    lines: Sequence[Mapping[str, object]],
    *,
    currency: str = CURRENCY,
) -> Order:
    """주문을 만든다 — 줄은 `{"sku": <SKU id>, "quantity": <양의 정수>}`. 금액은 SKU 가격에서
    서버가 계산한다. 재고는 확인만 한다(차감은 결제 승인 때)."""
    require(principal, SCOPE_ORDER)
    if currency != CURRENCY:
        raise Rejected.at("currency", "unsupported_currency", "원화(KRW)만 받는다")
    wanted = _merge(lines)
    with transaction.atomic():
        found = {
            sku.pk: sku for sku in Sku.objects.select_related("product").filter(pk__in=list(wanted))
        }
        for index, (sku_id, quantity) in enumerate(wanted.items()):
            sku = found.get(sku_id)
            if sku is None or not sku.active or sku.product.status != "active":
                raise Rejected.at(f"lines.{index}.sku", "sku_unavailable", "살 수 없는 상품이다")
            if sku.stock < quantity:
                raise Rejected.at(f"lines.{index}.quantity", "out_of_stock", "재고가 모자란다")
        subtotal = sum(found[sku_id].price * quantity for sku_id, quantity in wanted.items())
        order = Order(
            buyer_id=owner_of(principal),
            subtotal=subtotal,
            adjustment_total=0,
            total=subtotal,
            currency=CURRENCY,
            created_at=now(),
        )
        COMMERCE.check_initial("pending_payment", order)
        order.save(force_insert=True)
        for sku_id, quantity in wanted.items():
            sku = found[sku_id]
            OrderLine(
                order=order,
                sku=sku,
                product_name=sku.product.name,
                option_name=sku.name,
                unit_price=sku.price,
                quantity=quantity,
            ).save(force_insert=True)
        record(
            "commerce.order.created",
            order,
            {"status": (None, order.status), "total": (None, order.total)},
        )
        emit(
            ORDER_CREATED,
            payload={"order": order.pk, "total": order.total, "currency": order.currency},
            aggregate=order,
            event_id=f"{order.pk}:created",
            actor=principal,
        )
    return order
