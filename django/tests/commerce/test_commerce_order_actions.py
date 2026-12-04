"""주문 취소·이행·조회 — 서비스·HTTP·관리 명령(단위, SQLite 에서도 돈다).
규약: spec/modules/commerce.md 「취소·이행·조회」."""

from __future__ import annotations

import itertools
from io import StringIO
from typing import TYPE_CHECKING, Any, cast

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import Client

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.commerce import service
from sandcorp_kit.commerce.models import Order
from sandcorp_kit.commerce.orders import resolve_order
from sandcorp_kit.commerce.service import ORDER_CANCELLED, ORDER_FULFILLED
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import Conflict, NotFound, NotPermitted
from sandcorp_kit.core.events import emit
from sandcorp_kit.core.ops import system_principal
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.core.transitions import IllegalTransition
from sandcorp_kit.payments import fake
from sandcorp_kit.payments.errors import OrderNotPayable
from sandcorp_kit.payments.models import Payment, Refund
from tests.commerce.test_commerce_refund_hook import paid_order, refund_rows, request
from tests.commerce_helpers import Store, build_store, enter_store
from tests.payments_helpers import principal
from tests.people import login, member
from tests.shared_rows import shared_fixture

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse as Response

pytestmark = pytest.mark.django_db

PG = fake.PG
HANBIT = {"X-Tenant": "hanbit"}
_keys = itertools.count(1)
IDS: list[str] = []  # emitted 가 본 event_id


store = shared_fixture(build_store, enter_store, name="store")


@pytest.fixture
def emitted(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    seen: list[str] = []
    IDS.clear()

    def spy(name: str, **kwargs: Any) -> object:
        seen.append(name)
        IDS.append(str(kwargs.get("event_id")))
        return emit(name, **kwargs)

    monkeypatch.setattr("sandcorp_kit.commerce.service.emit", spy)
    return seen


def audit_rows(order: Order, action: str) -> list[AuditEvent]:
    return list(AuditEvent.objects.filter(action=action, target_id=order.pk))


def status_of(store: Store, order: Order) -> str:
    return store.reload(order).status


def hold_refund(store: Store, payment: Payment, status: str) -> None:
    """환불 행을 해당 상태로 직접 심는다(예약·요청·미확정·실패)."""
    from sandcorp_kit.core.clock import now

    with with_tenant(store.hanbit):
        Refund.objects.create(
            payment=payment,
            amount=payment.amount,
            status=status,
            idempotency_key=f"hold-{next(_keys)}",
            created_at=now(),
        )


# ── cancel: 성공 ─────────────────────────────────────────────────────────


def test_owner_cancels_a_pending_order(store: Store, emitted: list[str]) -> None:
    order = store.order((store.pen, 1))
    emitted.clear()
    with with_tenant(store.hanbit):
        done = service.cancel(store.buyer(), order.pk)
    assert done.status == "cancelled"
    assert status_of(store, order) == "cancelled"
    assert emitted == [ORDER_CANCELLED]
    assert IDS[-1] == f"{order.pk}:cancelled"
    row = audit_rows(order, "commerce.order.cancelled")[0]
    assert row.changes["status"] == ["pending_payment", "cancelled"]
    assert store.stock(store.pen) == 5  # 재고는 결제 승인 때만 움직인다


def test_manager_cancels_someone_elses_order(store: Store) -> None:
    order = store.order((store.pen, 1))
    with with_tenant(store.hanbit):
        assert service.cancel(store.manager(), order.pk).status == "cancelled"


def test_system_principal_cancels(store: Store) -> None:
    order = store.order((store.pen, 1))
    with with_tenant(store.hanbit):
        who = system_principal("cli:test", "cli")
        assert service.cancel(who, order.pk).status == "cancelled"


# ── cancel: 거부 ─────────────────────────────────────────────────────────


def test_cancel_without_scope_is_denied(store: Store) -> None:
    order = store.order((store.pen, 1))
    nobody = principal(store.hanbit, user="u1")
    with with_tenant(store.hanbit), pytest.raises(NotPermitted):
        service.cancel(nobody, order.pk)
    assert status_of(store, order) == "pending_payment"


def test_cancel_of_someone_elses_order_looks_missing(store: Store, emitted: list[str]) -> None:
    order = store.order((store.pen, 1))
    emitted.clear()
    with with_tenant(store.hanbit), pytest.raises(NotFound):
        service.cancel(store.buyer("u2"), order.pk)
    assert status_of(store, order) == "pending_payment"
    assert emitted == []
    assert audit_rows(order, "commerce.order.cancelled") == []


def test_cancel_of_another_tenants_order_looks_missing(store: Store) -> None:
    order = store.order((store.pen, 1))
    outsider = store.manager()
    with with_tenant(store.dasom), pytest.raises(NotFound):
        service.cancel(outsider, order.pk)
    assert status_of(store, order) == "pending_payment"


def test_cancel_of_an_unknown_order_is_not_found(store: Store) -> None:
    with with_tenant(store.hanbit), pytest.raises(NotFound):
        service.cancel(store.buyer(), "nope")


@pytest.mark.parametrize(
    "status", ["paid", "cancelled", "fulfilled", "refund_required", "refunded"]
)
def test_only_a_pending_order_can_be_cancelled(
    store: Store, emitted: list[str], status: str
) -> None:
    order = store.order((store.pen, 1))
    with with_tenant(store.hanbit):
        Order.objects.filter(pk=order.pk).update(status=status)
    emitted.clear()
    with with_tenant(store.hanbit), pytest.raises(IllegalTransition) as caught:
        service.cancel(store.buyer(), order.pk)
    assert isinstance(caught.value, Conflict)
    assert status_of(store, order) == status
    assert emitted == []
    assert audit_rows(order, "commerce.order.cancelled") == []


def test_a_paid_order_cannot_be_cancelled_and_stock_stays(store: Store) -> None:
    order, _ = paid_order(store)
    with with_tenant(store.hanbit), pytest.raises(IllegalTransition):
        service.cancel(store.buyer(), order.pk)
    assert status_of(store, order) == "paid"
    assert store.stock(store.pen) == 3


# ── fulfill: 성공 ────────────────────────────────────────────────────────


def test_manager_fulfills_a_paid_order(store: Store, emitted: list[str]) -> None:
    order, _ = paid_order(store)
    emitted.clear()
    with with_tenant(store.hanbit):
        done = service.fulfill(store.manager(), order.pk)
    assert done.status == "fulfilled"
    assert status_of(store, order) == "fulfilled"
    assert emitted == [ORDER_FULFILLED]
    assert IDS[-1] == f"{order.pk}:fulfilled"
    row = audit_rows(order, "commerce.order.fulfilled")[0]
    assert row.changes["status"] == ["paid", "fulfilled"]


def test_a_failed_refund_does_not_block_fulfilment(store: Store) -> None:
    order, payment = paid_order(store)
    hold_refund(store, payment, "failed")
    with with_tenant(store.hanbit):
        assert service.fulfill(store.manager(), order.pk).status == "fulfilled"


def test_system_principal_fulfills(store: Store) -> None:
    order, _ = paid_order(store)
    with with_tenant(store.hanbit):
        assert service.fulfill(system_principal("cli:test", "cli"), order.pk).status == "fulfilled"


# ── fulfill: 거부 ────────────────────────────────────────────────────────


def test_fulfil_needs_the_manage_scope(store: Store) -> None:
    order, _ = paid_order(store)
    with with_tenant(store.hanbit), pytest.raises(NotPermitted):
        service.fulfill(store.buyer(), order.pk)  # 주문자 본인도 운영자가 아니다
    assert status_of(store, order) == "paid"


def test_fulfil_of_another_tenants_order_looks_missing(store: Store) -> None:
    order, _ = paid_order(store)
    with with_tenant(store.dasom), pytest.raises(NotFound):
        service.fulfill(store.manager(), order.pk)
    assert status_of(store, order) == "paid"


@pytest.mark.parametrize(
    "status", ["pending_payment", "cancelled", "fulfilled", "refund_required", "refunded"]
)
def test_only_a_paid_order_can_be_fulfilled(store: Store, emitted: list[str], status: str) -> None:
    order = store.order((store.pen, 1))
    with with_tenant(store.hanbit):
        Order.objects.filter(pk=order.pk).update(status=status)
    emitted.clear()
    with with_tenant(store.hanbit), pytest.raises(IllegalTransition):
        service.fulfill(store.manager(), order.pk)
    assert status_of(store, order) == status
    assert emitted == []
    assert audit_rows(order, "commerce.order.fulfilled") == []


@pytest.mark.parametrize("held", ["reserved", "requested", "unknown", "completed"])
def test_a_refund_in_flight_or_done_blocks_fulfilment(
    store: Store, emitted: list[str], held: str
) -> None:
    order, payment = paid_order(store)
    hold_refund(store, payment, held)
    emitted.clear()
    with with_tenant(store.hanbit), pytest.raises(Conflict) as caught:
        service.fulfill(store.manager(), order.pk)
    assert caught.value.extra["reason"] == "refund_in_progress"
    assert status_of(store, order) == "paid"
    assert emitted == []
    assert audit_rows(order, "commerce.order.fulfilled") == []


def test_a_real_completed_refund_blocks_fulfilment(store: Store) -> None:
    """환불이 PG 까지 끝났어도 주문 닫기 구독자가 돌기 전(사건 배달 전)에는 주문이 아직 `paid`."""
    order, payment = paid_order(store)
    request(store, payment)
    assert store.reload(order).status == "paid"
    with with_tenant(store.hanbit), pytest.raises(Conflict):
        service.fulfill(store.manager(), order.pk)


# ── 이행 뒤 환불, 결제 불가 주문 ──────────────────────────────────────────


def test_refund_after_fulfilment_is_rejected_before_the_pg_call(store: Store) -> None:
    order, payment = paid_order(store)
    with with_tenant(store.hanbit):
        service.fulfill(store.manager(), order.pk)
    with pytest.raises(IllegalTransition):
        request(store, payment)
    assert refund_rows() == 0
    assert PG.cancel_effects == 0
    assert status_of(store, order) == "fulfilled"


def test_refund_of_a_cancelled_unpaid_order_has_no_payment_to_refund(store: Store) -> None:
    """취소된 주문에는 환불할 결제가 없다 — 환불 행도 PG 호출도 생기지 않는다."""
    order = store.order((store.pen, 1))
    with with_tenant(store.hanbit):
        service.cancel(store.buyer(), order.pk)
    assert refund_rows() == 0
    assert PG.cancel_effects == 0


@pytest.mark.parametrize(
    "status", ["paid", "cancelled", "fulfilled", "refund_required", "refunded"]
)
def test_resolve_order_rejects_every_non_pending_order(store: Store, status: str) -> None:
    order = store.order((store.pen, 1))
    with with_tenant(store.hanbit):
        Order.objects.filter(pk=order.pk).update(status=status)
        with pytest.raises(OrderNotPayable):
            resolve_order(store.buyer(), order.pk)


def test_a_cancelled_order_cannot_start_a_payment(store: Store) -> None:
    order = store.order((store.pen, 1))
    with with_tenant(store.hanbit):
        service.cancel(store.buyer(), order.pk)
    with pytest.raises(OrderNotPayable):
        store.start(order)


# ── 조회 ─────────────────────────────────────────────────────────────────


def test_orders_of_returns_mine_for_a_buyer_and_all_for_a_manager(store: Store) -> None:
    mine = store.order((store.pen, 1))
    theirs = store.order((store.pen, 1), who=store.buyer("u2"))
    with with_tenant(store.hanbit):
        assert {o.pk for o in service.orders_of(store.buyer())} == {mine.pk}
        assert {o.pk for o in service.orders_of(store.buyer("u2"))} == {theirs.pk}
        assert {o.pk for o in service.orders_of(store.manager())} == {mine.pk, theirs.pk}
        assert service.get_order(store.buyer(), mine.pk).pk == mine.pk
        with pytest.raises(NotFound):
            service.get_order(store.buyer(), theirs.pk)
        assert service.get_order(store.manager(), theirs.pk).pk == theirs.pk


def test_orders_of_never_crosses_tenants(store: Store) -> None:
    order = store.order((store.pen, 1))
    with with_tenant(store.dasom):
        assert list(service.orders_of(store.manager())) == []
        with pytest.raises(NotFound):
            service.get_order(store.manager(), order.pk)


def test_orders_of_requires_the_order_scope(store: Store) -> None:
    with with_tenant(store.hanbit), pytest.raises(NotPermitted):
        service.orders_of(principal(store.hanbit, user="u1"))


def test_orders_of_for_a_system_principal_sees_the_tenant(store: Store) -> None:
    mine = store.order((store.pen, 1))
    with with_tenant(store.hanbit):
        who: Principal = system_principal("cli:test", "cli")
        assert [o.pk for o in service.orders_of(who)] == [mine.pk]


# ── HTTP ─────────────────────────────────────────────────────────────────


def api(client: Client, method: str, path: str, data: object = None) -> Response:
    call: Any = getattr(client, method)
    if method == "get":
        return cast("Response", call(path, headers=HANBIT))
    return cast(
        "Response", call(path, data=data or {}, content_type="application/json", headers=HANBIT)
    )


def test_http_list_shows_mine_to_a_buyer_and_all_to_a_manager(store: Store) -> None:
    buyer = login(member(store.hanbit, "buyer", "staff"))
    boss = login(member(store.hanbit, "boss", "admin"))
    mine = api(buyer, "post", "/kit/commerce/cart/items", {"sku": store.pen.pk, "quantity": 1})
    assert mine.status_code == 201
    first = api(buyer, "post", "/kit/commerce/cart/checkout").json()["id"]
    second = api(boss, "post", "/kit/commerce/cart/items", {"sku": store.pen.pk, "quantity": 2})
    assert second.status_code == 201
    other = api(boss, "post", "/kit/commerce/cart/checkout").json()["id"]

    own = api(buyer, "get", "/kit/commerce/orders")
    assert own.status_code == 200
    assert [row["id"] for row in own.json()["items"]] == [first]
    everyone = api(boss, "get", "/kit/commerce/orders")
    assert {row["id"] for row in everyone.json()["items"]} == {first, other}
    narrowed = api(boss, "get", "/kit/commerce/orders?filter[status]=paid")
    assert narrowed.json()["items"] == []


def test_http_detail_hides_other_peoples_and_other_tenants_orders(store: Store) -> None:
    buyer = login(member(store.hanbit, "buyer", "staff"))
    api(buyer, "post", "/kit/commerce/cart/items", {"sku": store.pen.pk, "quantity": 1})
    oid = api(buyer, "post", "/kit/commerce/cart/checkout").json()["id"]

    body = api(buyer, "get", f"/kit/commerce/orders/{oid}").json()
    assert (body["id"], body["status"], body["total"]) == (oid, "pending_payment", 1000)
    assert [line["quantity"] for line in body["lines"]] == [1]

    stranger = login(member(store.hanbit, "stranger", "staff"))
    assert api(stranger, "get", f"/kit/commerce/orders/{oid}").status_code == 404
    boss = login(member(store.hanbit, "boss", "admin"))
    assert api(boss, "get", f"/kit/commerce/orders/{oid}").status_code == 200
    elsewhere = login(member(store.dasom, "elsewhere", "admin"))
    cross = elsewhere.get(f"/kit/commerce/orders/{oid}", headers={"X-Tenant": "dasom"})
    assert cross.status_code == 404
    listed = elsewhere.get("/kit/commerce/orders", headers={"X-Tenant": "dasom"})
    assert listed.json()["items"] == []


def test_http_cancel_and_fulfil_succeed(store: Store) -> None:
    buyer = login(member(store.hanbit, "buyer", "staff"))
    boss = login(member(store.hanbit, "boss", "admin"))
    api(buyer, "post", "/kit/commerce/cart/items", {"sku": store.pen.pk, "quantity": 1})
    oid = api(buyer, "post", "/kit/commerce/cart/checkout").json()["id"]
    done = api(buyer, "post", f"/kit/commerce/orders/{oid}/cancel")
    assert (done.status_code, done.json()["status"]) == (200, "cancelled")

    order, _ = paid_order(store)
    fulfilled = api(boss, "post", f"/kit/commerce/orders/{order.pk}/fulfill")
    assert (fulfilled.status_code, fulfilled.json()["status"]) == (200, "fulfilled")


def test_http_refusals(store: Store) -> None:
    order, payment = paid_order(store)
    pending = store.order((store.pen, 1))
    paths = (
        ("get", "/kit/commerce/orders"),
        ("get", f"/kit/commerce/orders/{pending.pk}"),
        ("post", f"/kit/commerce/orders/{pending.pk}/cancel"),
        ("post", f"/kit/commerce/orders/{order.pk}/fulfill"),
    )
    anon = Client()
    for method, path in paths:
        assert api(anon, method, path).status_code == 401, (method, path)

    viewer = login(member(store.hanbit, "v", "viewer"))
    for method, path in paths:
        assert api(viewer, method, path).status_code == 403, (method, path)

    buyer = login(member(store.hanbit, "buyer", "staff"))
    assert api(buyer, "post", f"/kit/commerce/orders/{order.pk}/fulfill").status_code == 403

    # 주문자(u1)가 아닌 사람: 남의 주문 취소는 404
    assert api(buyer, "post", f"/kit/commerce/orders/{pending.pk}/cancel").status_code == 404
    boss = login(member(store.hanbit, "boss", "admin"))
    assert api(boss, "post", f"/kit/commerce/orders/{order.pk}/cancel").status_code == 409
    assert api(boss, "post", f"/kit/commerce/orders/{pending.pk}/fulfill").status_code == 409
    assert api(boss, "post", "/kit/commerce/orders/nope/cancel").status_code == 404
    assert api(boss, "post", "/kit/commerce/orders/nope/fulfill").status_code == 404

    hold_refund(store, payment, "requested")
    blocked = api(boss, "post", f"/kit/commerce/orders/{order.pk}/fulfill")
    assert blocked.status_code == 409
    assert status_of(store, order) == "paid"


# ── 관리 명령 ────────────────────────────────────────────────────────────


def run_order(*args: str) -> str:
    out = StringIO()
    call_command("kit_commerce", "order", *args, "--tenant", "hanbit", stdout=out)
    return out.getvalue()


def test_command_lists_cancels_and_fulfils(store: Store) -> None:
    pending = store.order((store.pen, 1))
    paid, _ = paid_order(store)
    listing = run_order("list")
    assert pending.pk in listing and paid.pk in listing
    only_paid = run_order("list", "--status", "paid")
    assert paid.pk in only_paid and pending.pk not in only_paid

    assert run_order("cancel", "--id", pending.pk).strip() == f"{pending.pk} cancelled"
    assert run_order("fulfill", "--id", paid.pk).strip() == f"{paid.pk} fulfilled"
    assert status_of(store, pending) == "cancelled"
    assert status_of(store, paid) == "fulfilled"


def test_command_refusals(store: Store) -> None:
    paid, payment = paid_order(store)
    pending = store.order((store.pen, 1))
    with pytest.raises(CommandError, match="illegal_transition"):
        run_order("cancel", "--id", paid.pk)
    with pytest.raises(CommandError, match="illegal_transition"):
        run_order("fulfill", "--id", pending.pk)
    with pytest.raises(CommandError, match="not_found"):
        run_order("cancel", "--id", "nope")
    hold_refund(store, payment, "reserved")
    with pytest.raises(CommandError, match="conflict"):
        run_order("fulfill", "--id", paid.pk)
    with pytest.raises(CommandError):
        call_command("kit_commerce", "order", "list", "--tenant", "nope", stdout=StringIO())
    assert status_of(store, paid) == "paid"
