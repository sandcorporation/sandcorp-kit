"""재고 기록·조정 — 서비스·관리 명령·HTTP·목록·감사(단위, SQLite 에서도 돈다).

동시성(두 연결)은 `test_commerce_stock_race.py`."""

from __future__ import annotations

from collections.abc import Callable
from io import StringIO
from typing import TYPE_CHECKING, Any, cast

import pytest
from django.apps import apps
from django.contrib import admin
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import IntegrityError, OperationalError, transaction
from django.test import Client, RequestFactory

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.commerce import stock
from sandcorp_kit.commerce.admin import StockMovementAdmin
from sandcorp_kit.commerce.catalog import STOCK_MAX
from sandcorp_kit.commerce.lists import STOCK_MOVEMENTS
from sandcorp_kit.commerce.models import ImmutableRow, Sku, StockMovement
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import Conflict, NotFound, NotPermitted, Rejected, Transient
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


store = shared_fixture(build_store, enter_store, name="store")


def keeper(tenant: Tenant, *extra: str) -> Principal:
    return principal(tenant, "commerce.stock", *extra, user="keeper")


def rejected(call: object) -> Rejected:
    with pytest.raises(Rejected) as caught:
        call()  # type: ignore[operator]
    return caught.value


def movements(store: Store) -> list[StockMovement]:
    with with_tenant(store.hanbit):
        return list(StockMovement.objects.order_by("created_at", "id"))


def adjust(store: Store, sku: Sku, delta: object, **kwargs: Any) -> StockMovement:
    kwargs.setdefault("reason", "실사")
    with with_tenant(store.hanbit):
        return stock.adjust_stock(keeper(store.hanbit), sku.pk, delta, **kwargs)


# --- 서비스: 조정 ---


def test_adjust_up_and_down_write_ledger_rows(store: Store) -> None:
    up = adjust(store, store.pen, 4, reason="입고 확인")
    down = adjust(store, store.pen, -3, reason="파손")
    assert store.stock(store.pen) == 6
    assert (up.cause, up.delta, up.actor, up.reason) == ("adjust", 4, "keeper", "입고 확인")
    assert (down.cause, down.delta) == ("adjust", -3)
    assert up.order_id is None
    with with_tenant(store.hanbit):
        assert Sku.objects.get(pk=store.pen.pk).stock_revision == 2


def test_restock_is_a_separate_cause(store: Store) -> None:
    order = store.order((store.note, 2))
    store.pay(order)
    store.deliver()
    assert store.stock(store.note) == 0
    row = adjust(store, store.note, 2, restock=True, reason="환불 뒤 반품 입고", order_id=order.pk)
    assert (row.cause, row.delta, row.order_id) == ("restock", 2, order.pk)
    assert store.stock(store.note) == 2
    # 환불이 재고를 자동으로 되돌리지는 않는다 — 조정 한 줄만 새로 생겼다
    assert [m.cause for m in movements(store)] == ["sale", "restock"]


def test_adjust_rejections(store: Store) -> None:
    sku = store.pen
    bad: list[object] = [0, True, "3", 1.5, None]
    for delta in bad:
        with pytest.raises(Rejected) as failed:
            adjust(store, sku, delta)
        assert failed.value.fields["delta"] == ["invalid_delta"]
    assert rejected(lambda: adjust(store, sku, -1, restock=True)).fields["delta"] == [
        "invalid_delta"
    ]
    for huge in (STOCK_MAX + 1, -STOCK_MAX - 1, 10**100):
        error = rejected(lambda huge=huge: adjust(store, sku, huge))
        assert error.fields["delta"] == ["invalid_delta"]
    assert rejected(lambda: adjust(store, sku, 1, reason="  ")).fields["reason"] == ["required"]
    assert rejected(lambda: adjust(store, sku, 1, reason=None)).fields["reason"] == ["required"]
    assert rejected(lambda: adjust(store, sku, 1, reason="가" * 201)).fields["reason"] == [
        "too_long"
    ]
    assert rejected(lambda: adjust(store, sku, 1, dedupe_key="")).fields["dedupe_key"] == [
        "invalid_key"
    ]
    assert rejected(lambda: adjust(store, sku, 1, dedupe_key="k" * 192)).fields["dedupe_key"] == [
        "invalid_key"
    ]
    assert movements(store) == []
    assert store.stock(sku) == 5


def test_cannot_adjust_below_zero(store: Store) -> None:
    err = rejected(lambda: adjust(store, store.note, -3))
    assert err.fields["delta"] == ["out_of_stock"]
    assert store.stock(store.note) == 2
    assert movements(store) == []
    assert AuditEvent.objects.filter(action__startswith="commerce.stock").count() == 0
    adjust(store, store.note, -2)  # 딱 0 까지는 된다
    assert store.stock(store.note) == 0


def test_unknown_sku_scope_and_tenant(store: Store) -> None:
    with with_tenant(store.hanbit):
        with pytest.raises(NotFound):
            stock.adjust_stock(keeper(store.hanbit), "nope", 1, reason="x")
        with pytest.raises(NotPermitted):
            stock.adjust_stock(
                principal(store.hanbit, "commerce.product"), store.pen.pk, 1, reason="x"
            )
    # 다른 테넌트의 SKU 는 없는 것과 같다
    with with_tenant(store.dasom), pytest.raises(NotFound):
        stock.adjust_stock(keeper(store.dasom), store.pen.pk, 1, reason="x")
    assert store.stock(store.pen) == 5


def test_system_principal_skips_scope(store: Store) -> None:
    with with_tenant(store.hanbit):
        who = system_principal("cli:test", "cli")
        row = stock.adjust_stock(who, store.pen.pk, 1, reason="명령")
    assert row.actor == "cli:test"


# --- 서비스: 멱등 ---


def test_same_dedupe_key_applies_once(store: Store) -> None:
    first = adjust(store, store.pen, 2, dedupe_key="req-1")
    again = adjust(store, store.pen, 2, dedupe_key="req-1")
    assert again.pk == first.pk
    assert store.stock(store.pen) == 7
    assert len(movements(store)) == 1


def test_same_dedupe_key_with_other_content_conflicts(store: Store) -> None:
    adjust(store, store.pen, 2, dedupe_key="req-1")
    others: list[Callable[[], object]] = [
        lambda: adjust(store, store.pen, 3, dedupe_key="req-1"),
        lambda: adjust(store, store.note, 2, dedupe_key="req-1"),
        lambda: adjust(store, store.pen, 2, restock=True, dedupe_key="req-1"),
    ]
    for call in others:
        with pytest.raises(Conflict):
            call()
    assert store.stock(store.pen) == 7


def test_dedupe_key_is_unique_per_tenant_in_the_database(store: Store) -> None:
    row = adjust(store, store.pen, 1, dedupe_key="k")
    with with_tenant(store.hanbit), pytest.raises(IntegrityError), transaction.atomic():
        StockMovement(
            sku_id=row.sku_id,
            cause="adjust",
            delta=1,
            dedupe_key="k",
            created_at=now(),
        ).save(force_insert=True)


# --- 장부는 덧붙이기만 한다 ---


def test_ledger_rows_cannot_change_or_vanish(store: Store) -> None:
    row = adjust(store, store.pen, 1)
    with with_tenant(store.hanbit):
        row.delta = 9
        with pytest.raises(ImmutableRow):
            row.save()
        with pytest.raises(ImmutableRow):
            row.delete()
    assert movements(store)[0].delta == 1


def test_zero_delta_is_a_database_constraint(store: Store) -> None:
    with with_tenant(store.hanbit), pytest.raises(IntegrityError), transaction.atomic():
        StockMovement(
            sku_id=store.pen.pk,
            cause="adjust",
            delta=0,
            dedupe_key="zero",
            created_at=now(),
        ).save(force_insert=True)


def test_sale_rows_are_unique_per_order_sku_and_cause(store: Store) -> None:
    order = store.order((store.pen, 1))
    store.pay(order)
    store.deliver()
    with with_tenant(store.hanbit):
        assert StockMovement.objects.get(cause="sale").sku_id == store.pen.pk
        with pytest.raises(IntegrityError), transaction.atomic():
            StockMovement(
                order_id=order.pk,
                sku_id=store.pen.pk,
                cause="sale",
                delta=-1,
                dedupe_key="other",
                created_at=now(),
            ).save(force_insert=True)


# --- 판매 차감 ---


def test_sale_deduction_writes_one_row_per_line(store: Store) -> None:
    order = store.order((store.pen, 2), (store.note, 1))
    store.pay(order)
    store.deliver()
    rows = movements(store)
    assert sorted((r.sku_id, r.cause, r.delta) for r in rows) == sorted(
        [(store.pen.pk, "sale", -2), (store.note.pk, "sale", -1)]
    )
    assert {r.order_id for r in rows} == {order.pk}
    assert (store.stock(store.pen), store.stock(store.note)) == (3, 1)
    with with_tenant(store.hanbit):
        assert Sku.objects.get(pk=store.pen.pk).stock_revision == 1


def test_oversold_order_leaves_no_ledger_rows(store: Store) -> None:
    first = store.order((store.note, 2))
    second = store.order((store.note, 1), (store.pen, 1))
    store.pay(first)
    store.pay(second)
    store.deliver()
    assert store.reload(second).status == "refund_required"
    # 모자란 주문은 앞선 줄(볼펜)도 차감하지 않고 장부도 남기지 않는다
    assert store.stock(store.pen) == 5
    assert [(m.order_id, m.sku_id) for m in movements(store)] == [(first.pk, store.note.pk)]


# --- 교착·잠금 시간 초과 판별 ---


class _Driver(Exception):
    def __init__(self, *args: object, sqlstate: str | None = None) -> None:
        super().__init__(*args)
        self.sqlstate = sqlstate


def _wrapped(driver: Exception) -> OperationalError:
    error = OperationalError("x")
    error.__cause__ = driver
    return error


def test_lock_conflicts_are_told_from_other_database_errors() -> None:
    assert stock.is_lock_conflict(_wrapped(_Driver("deadlock", sqlstate="40P01")))
    assert stock.is_lock_conflict(_wrapped(_Driver("lock", sqlstate="55P03")))
    assert stock.is_lock_conflict(_wrapped(_Driver(1213, "Deadlock found")))
    assert stock.is_lock_conflict(_wrapped(_Driver(1205, "Lock wait timeout")))
    assert not stock.is_lock_conflict(_wrapped(_Driver("down", sqlstate="08006")))
    assert not stock.is_lock_conflict(_wrapped(_Driver(2006, "gone away")))
    assert not stock.is_lock_conflict(OperationalError("database is locked"))


@pytest.mark.django_db(transaction=True)
def test_retrying_repeats_lock_conflicts_only() -> None:
    calls: list[int] = []

    def flaky() -> str:
        calls.append(1)
        if len(calls) < 3:
            raise _wrapped(_Driver(1213, "Deadlock found"))
        return "done"

    assert stock.retrying(flaky) == "done"
    assert len(calls) == 3

    calls.clear()

    def always() -> str:
        calls.append(1)
        raise _wrapped(_Driver(1213, "Deadlock found"))

    with pytest.raises(Transient):
        stock.retrying(always)
    assert len(calls) == stock.ATTEMPTS

    calls.clear()

    def other() -> str:
        calls.append(1)
        raise _wrapped(_Driver(2006, "gone away"))

    with pytest.raises(OperationalError):
        stock.retrying(other)
    assert len(calls) == 1


def test_out_of_stock_is_not_retried(store: Store) -> None:
    calls: list[int] = []

    def work() -> None:
        calls.append(1)
        with with_tenant(store.hanbit), transaction.atomic():
            stock.apply_delta(store.note.pk, -3)

    with pytest.raises(stock.OutOfStock):
        stock.retrying(work)
    assert len(calls) == 1


@pytest.mark.django_db(transaction=True)
def test_retrying_gives_up_inside_an_outer_transaction(store: Store) -> None:
    calls: list[int] = []

    def work() -> str:
        calls.append(1)
        raise _wrapped(_Driver(1213, "Deadlock found"))

    with transaction.atomic(), pytest.raises(Transient):
        stock.retrying(work)
    assert len(calls) == 1  # 바깥 트랜잭션은 이미 죽었다 — 안에서 다시 하지 않는다


@pytest.mark.django_db(transaction=True)
def test_adjust_retries_a_deadlock_then_succeeds(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = stock.apply_delta
    calls: list[int] = []

    def flaky(sku_id: str, delta: int) -> None:
        calls.append(1)
        if len(calls) == 1:
            raise _wrapped(_Driver(1213, "Deadlock found"))
        real(sku_id, delta)

    monkeypatch.setattr(stock, "apply_delta", flaky)
    row = adjust(store, store.pen, 1)
    assert len(calls) == 2
    assert (row.delta, store.stock(store.pen)) == (1, 6)
    assert len(movements(store)) == 1


# --- 감사 ---


def test_adjust_writes_audit(store: Store) -> None:
    row = adjust(store, store.pen, -2, reason="파손")
    event = AuditEvent.objects.get(action="commerce.stock.adjust")
    assert (event.target_type, event.target_id) == ("sku", store.pen.pk)
    assert event.changes["stock"] == [5, 3]
    assert event.changes["reason"] == [None, "파손"]
    restocked = adjust(store, store.pen, 2, restock=True)
    assert AuditEvent.objects.filter(action="commerce.stock.restock").count() == 1
    assert restocked.pk != row.pk


def test_audit_app_is_installed() -> None:
    assert apps.is_installed("sandcorp_kit.audit")


def test_idempotent_replay_writes_no_second_audit(store: Store) -> None:
    adjust(store, store.pen, 1, dedupe_key="a")
    adjust(store, store.pen, 1, dedupe_key="a")
    assert AuditEvent.objects.filter(action="commerce.stock.adjust").count() == 1


# --- 목록 ---


def _list(who: Principal, params: dict[str, str]) -> dict[str, Any]:
    return cast("dict[str, Any]", STOCK_MOVEMENTS.run(who, params))


def test_history_shows_in_the_list(store: Store) -> None:
    adjust(store, store.pen, 3, reason="입고")
    adjust(store, store.pen, -1, reason="파손")
    adjust(store, store.note, 1, restock=True, reason="반품")
    who = keeper(store.hanbit)
    with with_tenant(store.hanbit):
        everything = _list(who, {})
        assert [r["delta"] for r in everything["items"]] == [1, -1, 3]  # 기본: 최근 순
        assert {"sku", "cause", "delta", "actor", "reason", "created_at"} <= set(
            everything["items"][0]
        )
        only_restock = _list(who, {"filter[cause]": "restock"})
        assert [r["reason"] for r in only_restock["items"]] == ["반품"]
        by_sku = _list(who, {"filter[sku]": store.pen.pk, "sort": "delta"})
        assert [r["delta"] for r in by_sku["items"]] == [-1, 3]
        found = _list(who, {"q": "파손"})
        assert [r["delta"] for r in found["items"]] == [-1]


def test_history_list_is_tenant_scoped_and_needs_scope(store: Store) -> None:
    adjust(store, store.pen, 3)
    with with_tenant(store.dasom):
        assert _list(keeper(store.dasom), {})["items"] == []


# --- HTTP ---


def api(client: Client, method: str, path: str, data: object = None) -> Response:
    call: Any = getattr(client, method)
    if method == "get":
        return cast("Response", call(path, headers=HANBIT))
    return cast(
        "Response", call(path, data=data or {}, content_type="application/json", headers=HANBIT)
    )


def test_http_adjust_and_history(store: Store) -> None:
    client = login(member(store.hanbit, "boss", "admin"))
    made = api(
        client,
        "post",
        f"/kit/commerce/skus/{store.pen.pk}/stock",
        {"delta": -2, "reason": "파손", "dedupe_key": "h1"},
    )
    assert made.status_code == 201
    body = made.json()
    assert (body["cause"], body["delta"], body["sku"]) == ("adjust", -2, store.pen.pk)
    replay = api(
        client,
        "post",
        f"/kit/commerce/skus/{store.pen.pk}/stock",
        {"delta": -2, "reason": "파손", "dedupe_key": "h1"},
    )
    assert replay.status_code == 201
    assert replay.json()["id"] == body["id"]
    back = api(
        client,
        "post",
        f"/kit/commerce/skus/{store.pen.pk}/stock",
        {"delta": 2, "reason": "반품", "restock": True},
    )
    assert back.json()["cause"] == "restock"
    listed = api(client, "get", "/kit/commerce/stock-movements?filter[cause]=restock")
    assert [r["reason"] for r in listed.json()["items"]] == ["반품"]
    assert store.stock(store.pen) == 5


def test_http_refusals(store: Store) -> None:
    path = f"/kit/commerce/skus/{store.pen.pk}/stock"
    viewer = login(member(store.hanbit, "v", "viewer"))
    assert api(viewer, "post", path, {"delta": 1, "reason": "x"}).status_code == 403
    assert viewer.get("/kit/commerce/stock-movements", headers=HANBIT).status_code == 403
    assert (
        Client().post(path, data={}, content_type="application/json", headers=HANBIT).status_code
        == 401
    )
    admin_client = login(member(store.hanbit, "boss", "admin"))
    bad = api(admin_client, "post", path, {"delta": 0, "reason": "x"})
    assert (bad.status_code, bad.json()["fields"]["delta"]) == (400, ["invalid_delta"])
    short = api(admin_client, "post", path, {"delta": -6, "reason": "x"})
    assert (short.status_code, short.json()["fields"]["delta"]) == (400, ["out_of_stock"])
    flag = api(admin_client, "post", path, {"delta": 1, "reason": "x", "restock": "yes"})
    assert (flag.status_code, flag.json()["fields"]["restock"]) == (400, ["invalid"])
    assert (
        api(
            admin_client, "post", "/kit/commerce/skus/nope/stock", {"delta": 1, "reason": "x"}
        ).status_code
        == 404
    )
    other = login(member(store.dasom, "d", "admin"))
    cross = other.post(
        path,
        data={"delta": 1, "reason": "x"},
        content_type="application/json",
        headers={"X-Tenant": "dasom"},
    )
    assert cross.status_code == 404
    assert store.stock(store.pen) == 5


# --- 관리 명령 ---


def test_command_adjust_and_list(store: Store) -> None:
    out = StringIO()
    call_command(
        "kit_commerce",
        "stock",
        "adjust",
        "--tenant",
        "hanbit",
        "--sku",
        store.pen.pk,
        "--delta",
        "-2",
        "--reason",
        "파손",
        "--key",
        "c1",
        stdout=out,
    )
    assert f"{store.pen.pk} adjust -2" in out.getvalue()
    call_command(
        "kit_commerce",
        "stock",
        "adjust",
        "--tenant",
        "hanbit",
        "--sku",
        store.pen.pk,
        "--delta",
        "2",
        "--reason",
        "반품",
        "--restock",
        stdout=StringIO(),
    )
    listing = StringIO()
    call_command(
        "kit_commerce", "stock", "list", "--tenant", "hanbit", "--sku", store.pen.pk, stdout=listing
    )
    lines = listing.getvalue().strip().splitlines()
    assert len(lines) == 2
    assert "restock +2 반품" in lines[0]
    assert "adjust -2 파손" in lines[1]
    assert store.stock(store.pen) == 5


def test_command_refusals(store: Store) -> None:
    base = ["kit_commerce", "stock", "adjust", "--tenant", "hanbit", "--sku", store.pen.pk]
    with pytest.raises(CommandError):
        call_command(*base, "--delta", "-9", "--reason", "x")
    with pytest.raises(CommandError):
        call_command(*base, "--delta", "1", "--reason", " ")
    with pytest.raises(CommandError):
        call_command(
            "kit_commerce", "stock", "adjust", "--tenant", "nope", "--sku", "x", "--delta", "1",
            "--reason", "x",
        )  # fmt: skip
    with pytest.raises(CommandError):
        call_command(
            "kit_commerce", "stock", "adjust", "--tenant", "hanbit", "--sku", "nope",
            "--delta", "1", "--reason", "x",
        )  # fmt: skip
    assert store.stock(store.pen) == 5
    assert movements(store) == []


# --- 관리 화면 ---


def test_admin_is_read_only(store: Store) -> None:
    model_admin = StockMovementAdmin(StockMovement, admin.AdminSite())
    request = RequestFactory().get("/")
    assert not model_admin.has_add_permission(request)
    assert not model_admin.has_change_permission(request)
    assert not model_admin.has_delete_permission(request)
