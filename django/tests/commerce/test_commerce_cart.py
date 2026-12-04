"""장바구니 — 서비스·HTTP·체크아웃 롤백(단위, SQLite 에서도 돈다)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

import pytest
from django.db import IntegrityError, transaction
from django.test import Client

from sandcorp_kit.commerce import cart, service
from sandcorp_kit.commerce.models import Cart, CartLine, Order, Sku
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import NotFound, NotPermitted, Rejected
from sandcorp_kit.core.principal import Principal
from tests.commerce_helpers import Store, build_store, enter_store
from tests.payments_helpers import principal
from tests.people import login, member
from tests.shared_rows import shared_fixture

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse as Response

pytestmark = pytest.mark.django_db

HANBIT = {"X-Tenant": "hanbit"}


store = shared_fixture(build_store, enter_store, name="store")


def lines(store: Store, who: Principal) -> dict[str, int]:
    with with_tenant(store.hanbit):
        return {line.sku_id: line.quantity for line in cart.lines_of(who)}


def codes(exc: pytest.ExceptionInfo[Rejected]) -> dict[str, list[str]]:
    return {field: list(found) for field, found in exc.value.fields.items()}


# --- 서비스: 성공 ---


def test_add_merges_same_sku_and_keeps_price_out(store: Store) -> None:
    who = store.buyer()
    with with_tenant(store.hanbit):
        cart.add_item(who, store.pen.pk, 1)
        cart.add_item(who, store.pen.pk, 2)
        cart.add_item(who, store.note.pk, 1)
    assert lines(store, who) == {store.pen.pk: 3, store.note.pk: 1}
    assert {f.name for f in CartLine._meta.get_fields()}.isdisjoint({"price", "unit_price"})


def test_add_does_not_check_or_hold_stock(store: Store) -> None:
    who = store.buyer()
    with with_tenant(store.hanbit):
        cart.add_item(who, store.note.pk, 50)  # 재고는 2
    assert lines(store, who) == {store.note.pk: 50}
    assert store.stock(store.note) == 2


def test_set_quantity_remove_and_clear(store: Store) -> None:
    who = store.buyer()
    with with_tenant(store.hanbit):
        cart.add_item(who, store.pen.pk, 1)
        cart.add_item(who, store.note.pk, 1)
        cart.set_quantity(who, store.pen.pk, 4)
    assert lines(store, who) == {store.pen.pk: 4, store.note.pk: 1}
    with with_tenant(store.hanbit):
        cart.remove_item(who, store.note.pk)
    assert lines(store, who) == {store.pen.pk: 4}
    with with_tenant(store.hanbit):
        assert cart.clear(who) == 1
        assert cart.clear(who) == 0
    assert lines(store, who) == {}


def test_checkout_creates_order_at_current_price_and_empties_cart(store: Store) -> None:
    who = store.buyer()
    with with_tenant(store.hanbit):
        cart.add_item(who, store.pen.pk, 2)
        cart.add_item(who, store.note.pk, 1)
        Sku.objects.filter(pk=store.pen.pk).update(price=1500)  # 담은 뒤 값이 바뀐다
        order = cart.checkout(who)
        assert order.total == 2 * 1500 + 3000
        assert order.buyer_id == "u1"
        assert {(line.sku_id, line.quantity, line.unit_price) for line in order.lines.all()} == {
            (store.pen.pk, 2, 1500),
            (store.note.pk, 1, 3000),
        }
    assert lines(store, who) == {}
    assert store.stock(store.pen) == 5  # 차감은 결제 승인 때


# --- 서비스: 거부 ---


def test_add_rejections(store: Store) -> None:
    who = store.buyer()
    with with_tenant(store.hanbit):
        for bad in (0, -1, True, 1.5, "2", None):
            with pytest.raises(Rejected) as exc:
                cart.add_item(who, store.pen.pk, bad)
            assert codes(exc) == {"quantity": ["invalid_quantity"]}
        with pytest.raises(Rejected) as exc:
            cart.add_item(who, store.inactive.pk, 1)
        assert codes(exc) == {"sku": ["sku_unavailable"]}
        with pytest.raises(Rejected) as exc:
            cart.add_item(who, "", 1)
        assert codes(exc) == {"sku": ["required"]}
        with pytest.raises(NotFound):
            cart.add_item(who, "nope", 1)
        with pytest.raises(Rejected) as exc:
            cart.add_item(who, store.pen.pk, cart.MAX_QUANTITY)
            cart.add_item(who, store.pen.pk, 1)  # 합이 한도를 넘는다
        assert codes(exc) == {"quantity": ["invalid_quantity"]}
    assert lines(store, who) == {store.pen.pk: cart.MAX_QUANTITY}


def test_missing_scope_is_refused_everywhere(store: Store) -> None:
    nobody = principal(store.hanbit, "payments.read", user="u9")
    with with_tenant(store.hanbit):
        for call in (
            lambda: cart.lines_of(nobody),
            lambda: cart.add_item(nobody, store.pen.pk, 1),
            lambda: cart.set_quantity(nobody, store.pen.pk, 1),
            lambda: cart.remove_item(nobody, store.pen.pk),
            lambda: cart.clear(nobody),
            lambda: cart.checkout(nobody),
        ):
            with pytest.raises(NotPermitted):
                call()
        assert Cart.objects.count() == 0


def test_change_and_remove_need_an_existing_line(store: Store) -> None:
    who = store.buyer()
    with with_tenant(store.hanbit):
        with pytest.raises(NotFound):
            cart.set_quantity(who, store.pen.pk, 1)
        with pytest.raises(NotFound):
            cart.remove_item(who, store.pen.pk)
        cart.add_item(who, store.pen.pk, 1)
        with pytest.raises(Rejected) as exc:
            cart.set_quantity(who, store.pen.pk, 0)
        assert codes(exc) == {"quantity": ["invalid_quantity"]}
    assert lines(store, who) == {store.pen.pk: 1}


def test_other_users_cart_is_out_of_reach(store: Store) -> None:
    mine, theirs = store.buyer("u1"), store.buyer("u2")
    with with_tenant(store.hanbit):
        cart.add_item(mine, store.pen.pk, 3)
        assert cart.lines_of(theirs) == []
        with pytest.raises(NotFound):
            cart.set_quantity(theirs, store.pen.pk, 1)
        with pytest.raises(NotFound):
            cart.remove_item(theirs, store.pen.pk)
        assert cart.clear(theirs) == 0
        with pytest.raises(Rejected) as exc:
            cart.checkout(theirs)
        assert codes(exc) == {"lines": ["empty_cart"]}
        assert Order.objects.count() == 0
    assert lines(store, mine) == {store.pen.pk: 3}


def test_other_tenants_cart_and_sku_are_out_of_reach(store: Store) -> None:
    mine = store.buyer("u1")
    with with_tenant(store.hanbit):
        cart.add_item(mine, store.pen.pk, 3)
    same_user_elsewhere = store.buyer("u1", store.dasom)
    with with_tenant(store.dasom):
        assert cart.lines_of(same_user_elsewhere) == []
        with pytest.raises(NotFound):
            cart.add_item(same_user_elsewhere, store.pen.pk, 1)  # 다른 테넌트의 SKU
        with pytest.raises(NotFound):
            cart.remove_item(same_user_elsewhere, store.pen.pk)
        with pytest.raises(Rejected):
            cart.checkout(same_user_elsewhere)
    assert lines(store, mine) == {store.pen.pk: 3}


def test_one_cart_per_user_per_tenant_and_unique_sku_in_db(store: Store) -> None:
    with with_tenant(store.hanbit):
        first = Cart.objects.create(owner_id="u1", created_at=now())
        with pytest.raises(IntegrityError), transaction.atomic():
            Cart.objects.create(owner_id="u1", created_at=now())
        CartLine.objects.create(cart=first, sku=store.pen, quantity=1, created_at=now())
        with pytest.raises(IntegrityError), transaction.atomic():
            CartLine.objects.create(cart=first, sku=store.pen, quantity=1, created_at=now())
        with pytest.raises(IntegrityError), transaction.atomic():
            CartLine.objects.create(cart=first, sku=store.note, quantity=0, created_at=now())


# --- 체크아웃 ---


def test_checkout_rollback_keeps_the_cart_when_the_order_is_refused(store: Store) -> None:
    who = store.buyer()
    with with_tenant(store.hanbit):
        cart.add_item(who, store.pen.pk, 1)
        cart.add_item(who, store.note.pk, 3)  # 재고 2 — 주문이 거부된다
        with pytest.raises(Rejected) as exc:
            cart.checkout(who)
        assert "out_of_stock" in str(codes(exc))
        assert Order.objects.count() == 0
    assert lines(store, who) == {store.pen.pk: 1, store.note.pk: 3}


def test_checkout_rollback_when_a_sku_was_switched_off_after_adding(store: Store) -> None:
    who = store.buyer()
    with with_tenant(store.hanbit):
        cart.add_item(who, store.pen.pk, 1)
        Sku.objects.filter(pk=store.pen.pk).update(active=False)
        with pytest.raises(Rejected) as exc:
            cart.checkout(who)
        assert codes(exc) == {"lines.0.sku": ["sku_unavailable"]}
        assert Order.objects.count() == 0
    assert lines(store, who) == {store.pen.pk: 1}


def test_checkout_rolls_back_the_order_if_clearing_fails(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    """주문은 만들어졌는데 장바구니를 못 비우면 주문도 함께 돌아간다."""
    who = store.buyer()
    with with_tenant(store.hanbit):
        cart.add_item(who, store.pen.pk, 1)

    def boom(*_: object, **__: object) -> None:
        raise RuntimeError("지우기 실패")

    with with_tenant(store.hanbit):
        monkeypatch.setattr(CartLine, "delete", boom, raising=False)
        monkeypatch.setattr(
            "sandcorp_kit.commerce.cart.create_order",
            _create_then_break(service.create_order),
        )
        with pytest.raises(RuntimeError):
            cart.checkout(who)
        assert Order.objects.count() == 0
    assert lines(store, who) == {store.pen.pk: 1}


def _create_then_break(real: Any) -> Any:
    def wrapper(who: Principal, items: Any) -> Order:
        real(who, items)
        raise RuntimeError("주문 뒤 실패")

    return wrapper


def test_empty_cart_cannot_check_out(store: Store) -> None:
    who = store.buyer()
    with with_tenant(store.hanbit):
        with pytest.raises(Rejected) as exc:
            cart.checkout(who)
        assert codes(exc) == {"lines": ["empty_cart"]}
        cart.add_item(who, store.pen.pk, 1)
        cart.remove_item(who, store.pen.pk)
        with pytest.raises(Rejected):
            cart.checkout(who)


# --- HTTP ---


def api(client: Client, method: str, path: str, data: object = None) -> Response:
    call: Any = getattr(client, method)
    if method == "get":
        return cast("Response", call(path, headers=HANBIT))
    return cast(
        "Response", call(path, data=data or {}, content_type="application/json", headers=HANBIT)
    )


def test_http_cart_flow(store: Store) -> None:
    client = login(member(store.hanbit, "buyer", "staff"))
    empty = api(client, "get", "/kit/commerce/cart")
    assert (empty.status_code, empty.json()) == (200, {"lines": [], "total": 0})
    added = api(client, "post", "/kit/commerce/cart/items", {"sku": store.pen.pk, "quantity": 2})
    assert added.status_code == 201
    api(client, "post", "/kit/commerce/cart/items", {"sku": store.note.pk, "quantity": 1})
    changed = api(client, "post", f"/kit/commerce/cart/items/{store.pen.pk}", {"quantity": 3})
    body = changed.json()
    assert changed.status_code == 200
    assert body["total"] == 3 * 1000 + 3000
    assert {line["sku"]: line["quantity"] for line in body["lines"]} == {
        store.pen.pk: 3,
        store.note.pk: 1,
    }
    assert api(client, "delete", f"/kit/commerce/cart/items/{store.note.pk}").status_code == 204
    done = api(client, "post", "/kit/commerce/cart/checkout")
    assert done.status_code == 201
    assert (done.json()["total"], done.json()["status"]) == (3000, "pending_payment")
    assert api(client, "get", "/kit/commerce/cart").json() == {"lines": [], "total": 0}
    api(client, "post", "/kit/commerce/cart/items", {"sku": store.pen.pk, "quantity": 1})
    assert api(client, "delete", "/kit/commerce/cart").status_code == 204
    assert api(client, "get", "/kit/commerce/cart").json()["lines"] == []


def test_http_refusals(store: Store) -> None:
    anon = Client()
    for method, path in (
        ("get", "/kit/commerce/cart"),
        ("post", "/kit/commerce/cart/items"),
        ("post", "/kit/commerce/cart/checkout"),
        ("delete", "/kit/commerce/cart"),
    ):
        assert api(anon, method, path).status_code == 401, (method, path)

    viewer = login(member(store.hanbit, "v", "viewer"))
    for method, path in (
        ("get", "/kit/commerce/cart"),
        ("post", "/kit/commerce/cart/items"),
        ("post", f"/kit/commerce/cart/items/{store.pen.pk}"),
        ("delete", f"/kit/commerce/cart/items/{store.pen.pk}"),
        ("delete", "/kit/commerce/cart"),
        ("post", "/kit/commerce/cart/checkout"),
    ):
        assert api(viewer, method, path).status_code == 403, (method, path)

    client = login(member(store.hanbit, "buyer", "staff"))
    bad = api(client, "post", "/kit/commerce/cart/items", {"sku": store.pen.pk, "quantity": 0})
    assert (bad.status_code, bad.json()["fields"]["quantity"]) == (400, ["invalid_quantity"])
    off = api(client, "post", "/kit/commerce/cart/items", {"sku": store.inactive.pk, "quantity": 1})
    assert (off.status_code, off.json()["fields"]["sku"]) == (400, ["sku_unavailable"])
    ghost = api(client, "post", "/kit/commerce/cart/items", {"sku": "nope", "quantity": 1})
    assert ghost.status_code == 404
    assert (
        api(client, "post", f"/kit/commerce/cart/items/{store.pen.pk}", {"quantity": 1}).status_code
        == 404
    )
    assert api(client, "delete", f"/kit/commerce/cart/items/{store.pen.pk}").status_code == 404
    empty = api(client, "post", "/kit/commerce/cart/checkout")
    assert (empty.status_code, empty.json()["fields"]["lines"]) == (400, ["empty_cart"])

    api(client, "post", "/kit/commerce/cart/items", {"sku": store.note.pk, "quantity": 9})
    short = api(client, "post", "/kit/commerce/cart/checkout")
    assert (short.status_code, short.json()["fields"]["lines.0.quantity"]) == (
        400,
        ["out_of_stock"],
    )
    assert len(api(client, "get", "/kit/commerce/cart").json()["lines"]) == 1  # 롤백


def test_http_other_user_and_other_tenant(store: Store) -> None:
    mine = login(member(store.hanbit, "buyer", "staff"))
    api(mine, "post", "/kit/commerce/cart/items", {"sku": store.pen.pk, "quantity": 2})
    theirs = login(member(store.hanbit, "buyer2", "staff"))
    assert api(theirs, "get", "/kit/commerce/cart").json()["lines"] == []
    assert api(theirs, "delete", f"/kit/commerce/cart/items/{store.pen.pk}").status_code == 404
    assert api(theirs, "post", "/kit/commerce/cart/checkout").status_code == 400
    assert len(api(mine, "get", "/kit/commerce/cart").json()["lines"]) == 1

    elsewhere = login(member(store.dasom, "buyer3", "staff"))
    cross = elsewhere.post(
        "/kit/commerce/cart/items",
        data={"sku": store.pen.pk, "quantity": 1},
        content_type="application/json",
        headers={"X-Tenant": "dasom"},
    )
    assert cross.status_code == 404
    assert elsewhere.get("/kit/commerce/cart", headers={"X-Tenant": "dasom"}).json()["lines"] == []
