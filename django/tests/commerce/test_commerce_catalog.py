"""상품·옵션·SKU — 서비스 규칙과 입구(HTTP·관리 명령·관리 화면)."""

from __future__ import annotations

from functools import partial
from io import StringIO
from typing import TYPE_CHECKING, Any, cast

import pytest
from django.contrib import admin
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import IntegrityError, transaction
from django.test import Client, RequestFactory

from sandcorp_kit.commerce import catalog
from sandcorp_kit.commerce.admin import ProductAdmin
from sandcorp_kit.commerce.lists import PRODUCTS
from sandcorp_kit.commerce.models import OptionAxis, OptionValue, Product, Sku
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import InvalidFilter, NotFound, NotPermitted, Rejected
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.ops import system_principal
from sandcorp_kit.core.principal import Principal
from tests.commerce_helpers import Store, build_store, enter_store
from tests.payments_helpers import principal
from tests.people import login, member
from tests.shared_rows import shared_fixture

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse as Response

pytestmark = pytest.mark.django_db

HANBIT = {"X-Tenant": "hanbit"}
BOOK_AXES = [
    {"name": "학년", "values": ["중1", "중2"]},
    {"name": "권", "values": ["상", "하"]},
]


store = shared_fixture(build_store, enter_store, name="store")


def boss(tenant: Tenant, *extra: str) -> Principal:
    return principal(tenant, "commerce.product", *extra, user="boss")


def _run(who: Principal, params: dict[str, str]) -> dict[str, Any]:
    return cast("dict[str, Any]", PRODUCTS.run(who, params))


def rejected(call: object) -> Rejected:
    with pytest.raises(Rejected) as caught:
        call()  # type: ignore[operator]
    return caught.value


# --- 서비스 ---


def test_product_without_options_gets_one_sku(store: Store) -> None:
    with with_tenant(store.hanbit):
        product = catalog.create_product(boss(store.hanbit), name="지우개", price=500, stock=7)
        skus = list(product.skus.all())
    assert [(s.price, s.stock, s.combo_key, s.active) for s in skus] == [(500, 7, "", True)]


def test_no_options_needs_price(store: Store) -> None:
    with with_tenant(store.hanbit):
        error = rejected(lambda: catalog.create_product(boss(store.hanbit), name="x"))
    assert error.code == "invalid_amount"


def test_at_most_three_axes(store: Store) -> None:
    axes = [{"name": f"축{n}", "values": ["a"]} for n in range(4)]
    with with_tenant(store.hanbit):
        error = rejected(lambda: catalog.create_product(boss(store.hanbit), name="x", axes=axes))
        assert error.code == "too_many_axes"
        ok = catalog.create_product(boss(store.hanbit), name="y", axes=axes[:3])
        assert ok.axes.count() == 3


def test_axis_limit_is_also_a_db_constraint(store: Store) -> None:
    with with_tenant(store.hanbit):
        product = catalog.create_product(boss(store.hanbit), name="y", axes=BOOK_AXES)
        with pytest.raises(IntegrityError), transaction.atomic():
            OptionAxis(product=product, name="넷째", position=3).save(force_insert=True)


def test_sku_per_combination(store: Store) -> None:
    who = boss(store.hanbit)
    with with_tenant(store.hanbit):
        book = catalog.create_product(who, name="교재", axes=BOOK_AXES)
        assert book.skus.count() == 0
        sku = catalog.create_sku(who, book.pk, values={"학년": "중1", "권": "상"}, price=9000)
        assert sku.name == "중1 / 상"
        assert sku.choices.count() == 2
        dup = rejected(
            lambda: catalog.create_sku(who, book.pk, values={"권": "상", "학년": "중1"}, price=1)
        )
        assert dup.code == "duplicate_combination"
        assert book.skus.count() == 1


def test_duplicate_combination_is_a_db_constraint(store: Store) -> None:
    who = boss(store.hanbit)
    with with_tenant(store.hanbit):
        book = catalog.create_product(who, name="교재", axes=BOOK_AXES)
        sku = catalog.create_sku(who, book.pk, values={"학년": "중1", "권": "상"}, price=1)
        with pytest.raises(IntegrityError), transaction.atomic():
            Sku(product=book, name="again", price=1, combo_key=sku.combo_key).save(
                force_insert=True
            )


def test_integrity_error_on_race_becomes_rejection(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    who = boss(store.hanbit)
    with with_tenant(store.hanbit):
        book = catalog.create_product(who, name="교재", axes=BOOK_AXES)
        catalog.create_sku(who, book.pk, values={"학년": "중1", "권": "상"}, price=1)
        # 존재 확인을 지나친 경합 — 유일 제약만 남는다.
        monkeypatch.setattr(
            "sandcorp_kit.commerce.catalog.Sku.objects.filter",
            lambda *a, **k: Sku.objects.none(),
        )
        error = rejected(
            lambda: catalog.create_sku(who, book.pk, values={"학년": "중1", "권": "상"}, price=2)
        )
    assert error.code == "duplicate_combination"


def test_sku_rejections(store: Store) -> None:
    who = boss(store.hanbit)
    with with_tenant(store.hanbit):
        book = catalog.create_product(who, name="교재", axes=BOOK_AXES)
        plain = catalog.create_product(who, name="펜", price=1)
        assert (
            rejected(lambda: catalog.create_sku(who, plain.pk, values={"a": "b"}, price=1)).code
            == "no_options"
        )
        assert (
            rejected(lambda: catalog.create_sku(who, book.pk, values={"학년": "중1"}, price=1)).code
            == "axes_mismatch"
        )
        assert (
            rejected(
                lambda: catalog.create_sku(
                    who, book.pk, values={"학년": "고1", "권": "상"}, price=1
                )
            ).code
            == "unknown_value"
        )
        with pytest.raises(NotFound):
            catalog.create_sku(who, "nope", values={}, price=1)


def test_archive_and_restore(store: Store) -> None:
    who = boss(store.hanbit)
    with with_tenant(store.hanbit):
        product = catalog.create_product(who, name="펜", price=1, stock=3)
        assert catalog.archive_product(who, product.pk).status == "archived"
        assert catalog.restore_product(who, product.pk).status == "active"
        sku = product.skus.get()
        assert catalog.set_sku_active(who, sku.pk, False).active is False


def test_scope_is_required_and_tenants_are_isolated(store: Store) -> None:
    with with_tenant(store.hanbit):
        product = catalog.create_product(boss(store.hanbit), name="펜", price=1)
        weak = principal(store.hanbit, "commerce.order")
        with pytest.raises(NotPermitted):
            catalog.create_product(weak, name="x", price=1)
        with pytest.raises(NotPermitted):
            catalog.archive_product(weak, product.pk)
    with with_tenant(store.dasom), pytest.raises(NotFound):
        catalog.archive_product(boss(store.dasom), product.pk)


def test_cost_is_validated(store: Store) -> None:
    with with_tenant(store.hanbit):
        error = rejected(
            lambda: catalog.create_product(boss(store.hanbit), name="x", price=1, cost=-1)
        )
    assert error.code == "invalid_amount"


# --- 목록 ---


def test_list_hides_cost_without_read_scope(store: Store) -> None:
    who = boss(store.hanbit)
    with with_tenant(store.hanbit):
        catalog.create_product(who, name="비싼 펜", price=1, cost=700)
        seen = _run(who, {"q": "펜"})
        assert all("cost" not in row for row in seen["items"])
        with pytest.raises(InvalidFilter):
            _run(who, {"filter[cost__gte]": "1"})
        with pytest.raises(InvalidFilter):
            _run(who, {"sort": "cost"})
        full = _run(
            boss(store.hanbit, "commerce.cost"), {"sort": "-cost", "filter[cost__gte]": "1"}
        )
        assert full["items"][0]["cost"] == 700  # NULL 의 앞뒤 순서는 DB 마다 달라 값 있는 줄만 본다


def test_list_search_filter_sort(store: Store) -> None:
    who = boss(store.hanbit)
    with with_tenant(store.hanbit):
        catalog.create_product(who, name="가 펜", price=1)
        old = catalog.create_product(who, name="나 펜", price=1)
        catalog.archive_product(who, old.pk)
        archived = _run(who, {"filter[status]": "archived"})
        assert {r["name"] for r in archived["items"]} == {"나 펜", "단종"}
        by_name = _run(who, {"sort": "-name", "q": "펜"})
        names = [r["name"] for r in by_name["items"] if r["name"] in {"가 펜", "나 펜"}]
        assert names == ["나 펜", "가 펜"]  # 문자 정렬 규칙은 DB 마다 달라 두 줄의 앞뒤만 본다


# --- HTTP ---


def api(client: Client, method: str, path: str, data: object = None) -> Response:
    call: Any = getattr(client, method)
    if method == "get":
        return cast("Response", call(path, headers=HANBIT))
    return cast(
        "Response", call(path, data=data or {}, content_type="application/json", headers=HANBIT)
    )


def test_http_flow(store: Store) -> None:
    client = login(member(store.hanbit, "boss", "admin"))
    made = api(
        client, "post", "/kit/commerce/products", {"name": "교재", "cost": 7000, "axes": BOOK_AXES}
    )
    assert made.status_code == 201
    pid = made.json()["id"]
    sku = api(
        client,
        "post",
        f"/kit/commerce/products/{pid}/skus",
        {"values": {"학년": "중1", "권": "상"}, "price": 12000, "stock": 3},
    )
    assert sku.status_code == 201
    again = api(
        client,
        "post",
        f"/kit/commerce/products/{pid}/skus",
        {"values": {"학년": "중1", "권": "상"}, "price": 1},
    )
    assert again.status_code == 400
    assert again.json()["fields"]["values"] == ["duplicate_combination"]
    shown = api(client, "get", f"/kit/commerce/products/{pid}")
    assert shown.json()["cost"] == 7000
    assert len(shown.json()["skus"]) == 1
    off = api(client, "post", f"/kit/commerce/skus/{sku.json()['id']}/active", {"active": False})
    assert (off.status_code, off.json()["active"]) == (200, False)
    arc = api(client, "post", f"/kit/commerce/products/{pid}/archive")
    assert arc.json()["status"] == "archived"
    rest = api(client, "post", f"/kit/commerce/products/{pid}/restore")
    assert rest.json()["status"] == "active"
    listed = api(client, "get", "/kit/commerce/products?q=교재")
    assert [r["name"] for r in listed.json()["items"]] == ["교재"]


def test_http_refusals(store: Store) -> None:
    anon = api(login(member(store.hanbit, "x", "viewer")), "post", "/kit/commerce/products", {})
    assert anon.status_code == 403
    from django.test import Client

    assert (
        Client()
        .post("/kit/commerce/products", data={}, content_type="application/json", headers=HANBIT)
        .status_code
        == 401
    )
    admin_client = login(member(store.hanbit, "boss", "admin"))
    bad = api(admin_client, "post", "/kit/commerce/products", {"name": ""})
    assert bad.status_code == 400
    missing = api(admin_client, "post", "/kit/commerce/products/nope/archive")
    assert missing.status_code == 404
    other = login(member(store.dasom, "d", "admin"))
    with with_tenant(store.hanbit):
        pid = catalog.create_product(boss(store.hanbit), name="펜", price=1).pk
    cross = other.post(
        f"/kit/commerce/products/{pid}/archive",
        data={},
        content_type="application/json",
        headers={"X-Tenant": "dasom"},
    )
    assert cross.status_code == 404


def test_http_cost_only_with_cost_scope(store: Store) -> None:
    with with_tenant(store.hanbit):
        pid = catalog.create_product(boss(store.hanbit), name="펜", price=1, cost=5).pk
    staff = login(member(store.hanbit, "p", "staff"))
    admin_client = login(member(store.hanbit, "a", "admin"))
    assert staff.get("/kit/commerce/products", headers=HANBIT).status_code == 200
    assert "cost" not in api(staff, "get", f"/kit/commerce/products/{pid}").json()
    assert "cost" in api(admin_client, "get", f"/kit/commerce/products/{pid}").json()


def test_buyer_reads_products_but_cannot_change_them(store: Store) -> None:
    """구매자(`commerce.order` 만) — 상품 목록·상세는 읽고, 원가는 못 보고, 변경은 거부된다."""
    with with_tenant(store.hanbit):
        pid = catalog.create_product(boss(store.hanbit), name="펜", price=1, cost=5).pk
        sku = Sku.objects.get(product_id=pid)
    buyer = login(member(store.hanbit, "buyer", "staff"))
    listed = api(buyer, "get", "/kit/commerce/products")
    assert listed.status_code == 200
    assert all("cost" not in row for row in listed.json()["items"])
    shown = api(buyer, "get", f"/kit/commerce/products/{pid}")
    assert (shown.status_code, "cost" in shown.json()) == (200, False)
    assert len(shown.json()["skus"]) == 1
    for method, path, body in (
        ("post", "/kit/commerce/products", {"name": "x", "price": 1}),
        ("post", f"/kit/commerce/products/{pid}/archive", None),
        ("post", f"/kit/commerce/products/{pid}/restore", None),
        ("post", f"/kit/commerce/skus/{sku.pk}/active", {"active": False}),
    ):
        assert api(buyer, method, path, body).status_code == 403, path
    viewer = login(member(store.hanbit, "v", "viewer"))
    assert viewer.get("/kit/commerce/products", headers=HANBIT).status_code == 403
    assert viewer.get(f"/kit/commerce/products/{pid}", headers=HANBIT).status_code == 403


# --- 입력 검사 ---


def test_axes_elements_must_be_objects(store: Store) -> None:
    with with_tenant(store.hanbit):
        error = rejected(
            lambda: catalog.create_product(
                boss(store.hanbit),
                name="x",
                axes=[None],  # type: ignore[list-item]
            )
        )
    assert error.fields == {"axes.0": ["invalid"]}
    client = login(member(store.hanbit, "boss", "admin"))
    bad = api(client, "post", "/kit/commerce/products", {"name": "x", "axes": [None, "a", 3]})
    assert bad.status_code == 400
    assert bad.json()["fields"]["axes.0"] == ["invalid"]


def test_amounts_and_stock_have_an_upper_bound(store: Store) -> None:
    who = boss(store.hanbit)
    huge = 10**100
    cases: tuple[tuple[str, dict[str, Any]], ...] = (
        ("price", {"price": huge}),
        ("cost", {"price": 1, "cost": catalog.PRICE_MAX + 1}),
        ("stock", {"price": 1, "stock": catalog.STOCK_MAX + 1}),
    )
    with with_tenant(store.hanbit):
        for field, args in cases:
            error = rejected(partial(catalog.create_product, who, name="x", **args))
            assert error.fields == {field: ["too_large"]}
        book = catalog.create_product(who, name="교재", axes=BOOK_AXES)
        values = {"학년": "중1", "권": "상"}
        for field, args in (("price", {"price": huge}), ("stock", {"price": 1, "stock": huge})):
            error = rejected(partial(catalog.create_sku, who, book.pk, values=values, **args))
            assert error.fields == {field: ["too_large"]}
        edge = catalog.create_product(
            who,
            name="한도",
            price=catalog.PRICE_MAX,
            cost=catalog.PRICE_MAX,
            stock=catalog.STOCK_MAX,
        )
        assert edge.skus.get().price == catalog.PRICE_MAX
    client = login(member(store.hanbit, "boss", "admin"))
    over = api(client, "post", "/kit/commerce/products", {"name": "x", "price": huge})
    assert over.status_code == 400
    assert over.json()["fields"]["price"] == ["too_large"]


def test_sku_name_longer_than_the_column_is_rejected(store: Store) -> None:
    who = boss(store.hanbit)
    axes = [
        {"name": "가", "values": ["a" * 100]},
        {"name": "나", "values": ["b" * 100]},
    ]
    with with_tenant(store.hanbit):
        book = catalog.create_product(who, name="긴 옵션", axes=axes)
        error = rejected(
            lambda: catalog.create_sku(
                who, book.pk, values={"가": "a" * 100, "나": "b" * 100}, price=1
            )
        )
        assert error.fields == {"values": ["name_too_long"]}
        assert not Sku.objects.filter(product=book).exists()


# --- 관리 명령 ---


def test_command_product_and_sku(store: Store) -> None:
    out = StringIO()
    call_command(
        "kit_commerce",
        "product",
        "add",
        "--tenant",
        "hanbit",
        "--name",
        "교재",
        "--axis",
        "학년=중1,중2",
        "--axis",
        "권=상,하",
        stdout=out,
    )
    with with_tenant(store.hanbit):
        book = Product.objects.get(name="교재")
    call_command(
        "kit_commerce",
        "sku",
        "add",
        "--tenant",
        "hanbit",
        "--product",
        book.pk,
        "--value",
        "학년=중1",
        "--value",
        "권=하",
        "--price",
        "9000",
        stdout=out,
    )
    with pytest.raises(CommandError):
        call_command(
            "kit_commerce",
            "sku",
            "add",
            "--tenant",
            "hanbit",
            "--product",
            book.pk,
            "--value",
            "학년=중1",
            "--value",
            "권=하",
            "--price",
            "9000",
            stdout=out,
        )
    call_command(
        "kit_commerce", "product", "archive", "--tenant", "hanbit", "--id", book.pk, stdout=out
    )
    call_command("kit_commerce", "product", "list", "--tenant", "hanbit", stdout=out)
    assert "교재" in out.getvalue()
    with with_tenant(store.hanbit):
        assert Product.objects.get(pk=book.pk).status == "archived"
        assert OptionValue.objects.filter(axis__product=book).count() == 4


def test_command_refuses_unknown_tenant_and_product(store: Store) -> None:
    with pytest.raises(CommandError):
        call_command(
            "kit_commerce", "product", "add", "--tenant", "nope", "--name", "x", "--price", "1"
        )
    with pytest.raises(CommandError):
        call_command("kit_commerce", "product", "archive", "--tenant", "hanbit", "--id", "nope")


def test_system_principal_skips_scope(store: Store) -> None:
    with with_tenant(store.hanbit):
        who = system_principal("cli:test", "cli")
        assert catalog.create_product(who, name="펜", price=1).status == "active"


# --- 관리 화면 ---


def test_admin_is_read_only(store: Store) -> None:
    site = admin.AdminSite()
    model_admin = ProductAdmin(Product, site)
    request = RequestFactory().get("/")
    assert not model_admin.has_add_permission(request)
    assert not model_admin.has_change_permission(request)
    assert not model_admin.has_delete_permission(request)
    assert "cost" in (model_admin.exclude or ())
