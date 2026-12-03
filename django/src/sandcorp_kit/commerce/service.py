"""주문 서비스(spec/modules/commerce.md) — 주문 만들기와 상태 전이표.

`Order.status` 는 `COMMERCE` 전이표로만 쓴다(조건부 UPDATE). 사건·감사는 이 모듈의 함수가 업무
쓰기와 같은 트랜잭션에서 낸다. 결제 승인 사건을 받는 쪽은 `subscribers.py` 다."""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence

from django.apps import apps
from django.db import transaction
from django.db.models import Q, QuerySet

from sandcorp_kit.audit.security import deny
from sandcorp_kit.commerce.catalog import MONEY_MAX
from sandcorp_kit.commerce.models import Order, OrderLine, Sku
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.errors import Conflict, NotFound, Rejected
from sandcorp_kit.core.events import declare_event, emit
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.core.scopes import covers
from sandcorp_kit.core.transitions import DONE, OPEN, Edge, StateMachine
from sandcorp_kit.payments.models import Refund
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
        if subtotal > MONEY_MAX:  # 칼럼 범위를 넘는 합계는 DB 오류가 아니라 입력 오류다
            raise Rejected.at("lines", "total_too_large", "주문 합계가 너무 크다")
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


def _locked(order_id: str) -> Order:
    """문맥 테넌트의 주문 행을 잠그고 읽는다(없거나 다른 테넌트면 `NotFound`). 취소·이행은 주문을
    **먼저** 잠근다 — 결제 행은 잠그지 않는다(결제 → 주문 순서인 훅·구독자와 고리가 없다)."""
    order = Order.objects.select_for_update().filter(pk=order_id).first()
    if order is None:
        raise NotFound("주문이 없다")
    return order


def is_manager(principal: Principal) -> bool:
    """운영자(`commerce.order.manage`, `commerce.*`·`*` 포함)인가 — 관리 명령의 `system` 주체는
    스코프 없이 운영자다. 3단 스코프라 `require` 의 문법 검사에는 못 올리고 비교만 한다."""
    return principal.kind == "system" or covers(principal.scopes, SCOPE_MANAGE)


def _manager(principal: Principal) -> bool:
    if principal.kind == "system":
        return True
    require(principal, SCOPE_ORDER)
    return is_manager(principal)


def cancel(principal: Principal, order_id: str) -> Order:
    """결제 대기 주문을 취소한다 — 주문자 본인 또는 `commerce.order.manage`. 결제가 시작된 주문
    (`paid` 등)은 취소할 수 없다(환불은 M9 도구). 취소 뒤 늦게 온 결제 승인은 `late_pay` 로
    `refund_required` 가 된다. 재고는 결제 승인 때만 움직이므로 되돌릴 것이 없다."""
    manager = _manager(principal)
    with transaction.atomic():
        order = _locked(order_id)
        if not manager and order.buyer_id != owner_of(principal):
            raise NotFound("주문이 없다")  # 남의 주문은 있는지도 알리지 않는다
        old = order.status
        COMMERCE.transition_or_raise(Order.objects, order.pk, "cancel")
        order.refresh_from_db()
        record("commerce.order.cancelled", order, {"status": (old, order.status)})
        emit(
            ORDER_CANCELLED,
            payload={"order": order.pk, "total": order.total, "currency": order.currency},
            aggregate=order,
            event_id=f"{order.pk}:cancelled",
            actor=principal,
        )
    return order


_REFUND_HELD = (
    Refund.Status.RESERVED,
    Refund.Status.REQUESTED,
    Refund.Status.UNKNOWN,
    Refund.Status.COMPLETED,
)


def fulfill(principal: Principal, order_id: str) -> Order:
    """결제된 주문을 이행(`paid` → `fulfilled`)한다 — `commerce.order.manage` 만. 주문을 잠근 뒤
    묶인 결제의 환불 행(예약·요청·미확정·완료)을 잠그고 읽어, 하나라도 있으면 거부한다. 이행 뒤
    환불은 정책 훅이 PG 호출 전에 막는다."""
    if not is_manager(principal):
        raise deny(SCOPE_MANAGE)
    with transaction.atomic():
        order = _locked(order_id)
        COMMERCE.check(order.status, "fulfill")
        if order.payment_id is not None:
            held = list(
                Refund.objects.select_for_update()
                .filter(payment_id=order.payment_id, status__in=_REFUND_HELD)
                .values_list("pk", flat=True)
            )
            if held:
                raise Conflict(
                    "환불이 걸려 있어 이행할 수 없다", extra={"reason": "refund_in_progress"}
                )
        old = order.status
        COMMERCE.transition_or_raise(Order.objects, order.pk, "fulfill")
        order.refresh_from_db()
        record("commerce.order.fulfilled", order, {"status": (old, order.status)})
        emit(
            ORDER_FULFILLED,
            payload={"order": order.pk, "total": order.total, "currency": order.currency},
            aggregate=order,
            event_id=f"{order.pk}:fulfilled",
            actor=principal,
        )
    return order


def orders_of(principal: Principal) -> QuerySet[Order]:
    """조회 범위 — `commerce.order.manage` 는 문맥 테넌트의 모든 주문, 아니면 내 주문만(`system`
    주체는 전체). 다른 테넌트 주문은 어느 쪽에도 없다."""
    if principal.kind != "system":
        require(principal, SCOPE_ORDER)
    rows = Order.objects.all()
    if is_manager(principal):
        return rows
    return rows.filter(buyer_id=owner_of(principal))


def get_order(principal: Principal, order_id: str) -> Order:
    """주문 하나 — 내 주문(또는 운영자). 남의 주문·다른 테넌트의 주문은 `NotFound`(존재를 드러내지
    않는다)."""
    order = orders_of(principal).filter(pk=order_id).first()
    if order is None:
        raise NotFound("주문이 없다")
    return order
