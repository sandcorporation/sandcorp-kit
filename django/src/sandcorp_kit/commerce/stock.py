"""재고 쓰기 — 재고 칸(`Sku.stock`)을 바꾸는 곳은 이 모듈 하나다(spec/modules/commerce.md 「재고」).

- `apply_delta` — `UPDATE sku SET stock = stock + :d, stock_revision = stock_revision + 1
  WHERE id = :id [AND stock >= -:d]`. 모자란지는 이 조건부 UPDATE 의 0행으로 가른다(1차 보장).
  `stock >= 0` CHECK 는 2차 안전망이다.
- `deduct` — 결제 승인 때의 판매 차감. SKU id 순서로 `apply_delta` 와 `sale` 장부 한 줄씩.
- `adjust_stock` — 운영자 조정(`adjust`·`restock`). 환불 뒤 재고 복구도 이것이다
  (자동으로 되돌리지 않는다).
- `retrying` — 교착·잠금 시간 초과(`is_lock_conflict`)는 재고 부족과 다르다. 트랜잭션 통째로 다시
  시도하고, 바깥 트랜잭션 안이라 다시 못 하면 `Transient`. 재고 부족(`OutOfStock`)은 다시 시도하지
  않는다."""

from __future__ import annotations

from collections.abc import Callable, Mapping

from django.apps import apps
from django.db import IntegrityError, OperationalError, connection, transaction
from django.db.models import F

from sandcorp_kit.commerce import channel
from sandcorp_kit.commerce.catalog import STOCK_MAX
from sandcorp_kit.commerce.models import OrderLine, Sku, StockMovement
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.errors import Conflict, NotFound, Rejected, Transient
from sandcorp_kit.core.ids import new_ulid
from sandcorp_kit.core.integrity import is_violation
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.core.scoped import get_scoped, scoped_update
from sandcorp_kit.perm.check import require

SCOPE_STOCK = "commerce.stock"
ATTEMPTS = 3
REASON_LIMIT = 200
KEY_LIMIT = 191

# PostgreSQL: 40P01 교착, 40001 직렬화 실패, 55P03 잠금 시간 초과.
_PG_LOCK_STATES = frozenset({"40P01", "40001", "55P03"})
# MySQL: 1213 교착, 1205 잠금 대기 시간 초과.
_MYSQL_LOCK_CODES = frozenset({1213, 1205})


class OutOfStock(Exception):
    """재고가 모자라 조건부 UPDATE 가 0행이었다 — 교착과 다른 일이다."""

    def __init__(self, sku_id: str) -> None:
        super().__init__(sku_id)
        self.sku_id = sku_id


def is_lock_conflict(error: BaseException) -> bool:
    """교착·잠금 시간 초과 — 다시 시도하면 될 수 있는 DB 오류인가. 재고 부족은 오류가 아니라
    0행이라 여기에 오지 않는다."""
    cause = error.__cause__ if error.__cause__ is not None else error
    diag = getattr(cause, "diag", None)
    state = getattr(cause, "sqlstate", None) or getattr(diag, "sqlstate", None)
    if isinstance(state, str) and state in _PG_LOCK_STATES:
        return True
    args: tuple[object, ...] = tuple(getattr(cause, "args", ()))
    return bool(args) and args[0] in _MYSQL_LOCK_CODES


def retrying[T](work: Callable[[], T], *, attempts: int = ATTEMPTS) -> T:
    """`work` 를 트랜잭션 통째로 다시 시도한다 — 교착·잠금 시간 초과만, `attempts` 번까지.

    교착은 트랜잭션 전체를 되돌리므로 `work` 가 가장 바깥 `transaction.atomic()` 을 스스로 열어야
    한다. 이미 바깥 트랜잭션 안이면 다시 시도할 수 없어 바로 `Transient`(사건이 다시 배달된다)."""
    for attempt in range(1, attempts + 1):
        try:
            return work()
        except OperationalError as exc:
            if not is_lock_conflict(exc):
                raise
            if connection.in_atomic_block or attempt == attempts:
                raise Transient("재고 잠금을 얻지 못했다 — 다시 시도한다") from exc
    raise AssertionError("unreachable")  # pragma: no cover — attempts >= 1


def apply_delta(sku_id: str, delta: int) -> None:
    """한 SKU 의 재고를 `delta` 만큼 바꾼다 — 줄면 `stock >= -delta` 조건이 붙는다.

    0행이면 SKU 가 없는 것(`NotFound`)이거나 재고가 모자란 것(`OutOfStock`)이다. 호출하는 쪽이
    바깥 트랜잭션·세이브포인트를 쥔다. 바뀌면 채널 동기화 작업(Outbox)을 같은 트랜잭션에 쓴다."""
    queryset = Sku.objects.filter(pk=sku_id)
    if delta < 0:
        queryset = queryset.filter(stock__gte=-delta)
    changed = scoped_update(
        queryset, stock=F("stock") + delta, stock_revision=F("stock_revision") + 1
    )
    if changed:
        # 같은 트랜잭션에서 채널 동기화 작업을 쓴다(채널 호출은 워커가 한다)
        channel.enqueue_stock(sku_id)
        return
    # 0행 뒤의 확인은 잠금 읽기다 — MySQL REPEATABLE READ 의 일반 SELECT 는 바깥 트랜잭션의 첫
    # 스냅샷이라 그 뒤에 만들어진 SKU 를 「없다」로 잘못 가른다
    if (
        Sku.objects.select_for_update().filter(pk=sku_id).values_list("pk", flat=True).first()
        is None
    ):
        raise NotFound("SKU 가 없다")
    raise OutOfStock(sku_id)


def deduct(order_id: str, payment_id: str) -> None:
    """주문 줄마다 SKU id 순으로 판매 차감 + `sale` 장부. 한 줄이라도 모자라면 `OutOfStock`
    (호출하는 쪽의 세이브포인트가 앞선 차감을 되돌린다)."""
    # 주문 줄도 잠금 읽기다 — 일반 SELECT 는 MySQL REPEATABLE READ 의 첫 스냅샷이라 그 뒤에 만들어진
    # 주문의 줄이 안 보이면 차감 없이 결제 완료로 넘어간다
    for line in OrderLine.objects.select_for_update().filter(order_id=order_id).order_by("sku_id"):
        apply_delta(line.sku_id, -line.quantity)
        StockMovement(
            order_id=order_id,
            sku_id=line.sku_id,
            cause=StockMovement.Cause.SALE,
            delta=-line.quantity,
            dedupe_key=f"{payment_id}:sale:{line.sku_id}",
            created_at=now(),
        ).save(force_insert=True)


def _guard(principal: Principal) -> None:
    """관리 명령의 `system` 주체는 스코프 없이 통과한다(HTTP·MCP 주체는 `system` 이 될 수 없다)."""
    if principal.kind != "system":
        require(principal, SCOPE_STOCK)


def _audit(movement: StockMovement, changes: Mapping[str, tuple[object, object]]) -> None:
    if not apps.is_installed("sandcorp_kit.audit"):
        return
    from sandcorp_kit.audit.record import jsonable, record_change

    record_change(
        f"commerce.stock.{movement.cause}",
        target_type="sku",
        target_id=movement.sku_id,
        changes={name: (jsonable(a), jsonable(b)) for name, (a, b) in changes.items()},
    )


def _actor(principal: Principal) -> str:
    return (principal.user_id or principal.sub)[:KEY_LIMIT]


def adjust_stock(
    principal: Principal,
    sku_id: str,
    delta: object,
    *,
    reason: object,
    restock: bool = False,
    order_id: str | None = None,
    dedupe_key: object = None,
) -> StockMovement:
    """운영자 재고 조정 — `adjust`(늘림·줄임) 또는 `restock`(환불·반품 뒤 복구, 늘림만).

    `dedupe_key` 를 주면 같은 요청을 다시 보내도 한 번만 반영되고 처음 장부 줄이 돌아온다(같은
    키로 다른 내용이면 `Conflict`). 줄여서 0 아래로 내려가는 조정은 `Rejected`(`out_of_stock`).
    교착·잠금 시간 초과는 트랜잭션 통째로 다시 시도한다."""
    _guard(principal)
    if isinstance(delta, bool) or not isinstance(delta, int) or delta == 0:
        raise Rejected.at("delta", "invalid_delta", "0 이 아닌 정수여야 한다")
    if abs(delta) > STOCK_MAX:
        raise Rejected.at("delta", "invalid_delta", f"절댓값이 {STOCK_MAX} 이하여야 한다")
    if restock and delta < 0:
        raise Rejected.at("delta", "invalid_delta", "재입고는 늘리는 수량이어야 한다")
    if not isinstance(reason, str) or not reason.strip():
        raise Rejected.at("reason", "required", "비어 있을 수 없다")
    if len(reason) > REASON_LIMIT:
        raise Rejected.at("reason", "too_long", f"{REASON_LIMIT}자 이하여야 한다")
    if dedupe_key is None:
        key = f"adjust:{new_ulid()}"
    elif isinstance(dedupe_key, str) and dedupe_key.strip() and len(dedupe_key) <= KEY_LIMIT:
        key = dedupe_key
    else:
        raise Rejected.at("dedupe_key", "invalid_key", f"1~{KEY_LIMIT}자 문자열이어야 한다")
    cause = StockMovement.Cause.RESTOCK if restock else StockMovement.Cause.ADJUST

    def previous(*, lock: bool = False) -> StockMovement | None:
        # 유일 키 충돌 뒤에는 잠금 읽기로 찾는다 — MySQL REPEATABLE READ 의 일반 SELECT 는 바깥
        # 트랜잭션의 첫 스냅샷이라 방금 커밋된 승자를 못 본다. (처음 확인은 없는 키에 갭 잠금을
        # 걸지 않도록 일반 읽기다)
        rows = StockMovement.objects.select_for_update() if lock else StockMovement.objects
        found = rows.filter(dedupe_key=key).first()
        if found is None:
            return None
        if found.sku_id != sku_id or found.delta != delta or found.cause != cause:
            raise Conflict("같은 dedupe_key 로 다른 재고 조정이 이미 있다")
        return found

    def work() -> StockMovement:
        try:
            with transaction.atomic():
                again = previous()
                if again is not None:
                    return again
                before = get_scoped(Sku, sku_id).stock
                apply_delta(sku_id, delta)
                movement = StockMovement(
                    order_id=order_id,
                    sku_id=sku_id,
                    cause=cause,
                    delta=delta,
                    dedupe_key=key,
                    actor=_actor(principal),
                    reason=reason.strip(),
                    created_at=now(),
                )
                movement.save(force_insert=True)
                _audit(
                    movement,
                    {"stock": (before, before + delta), "reason": (None, movement.reason)},
                )
                return movement
        except IntegrityError as exc:
            # 같은 키의 동시 요청이 먼저 들어갔다 — 그쪽 줄을 돌려준다(차감은 되돌아갔다)
            if not is_violation(exc, StockMovement, "kit_commerce_movement_key"):
                raise
            with transaction.atomic():
                winner = previous(lock=True)
            if winner is None:
                raise
            return winner

    try:
        return retrying(work)
    except Sku.DoesNotExist:
        raise NotFound("SKU 가 없다") from None
    except OutOfStock:
        raise Rejected.at("delta", "out_of_stock", "재고가 모자라 줄일 수 없다") from None
