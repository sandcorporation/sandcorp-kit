"""판매 채널 동기화 — 최종 효과(채널이 최신 값을 갖는가)로 가른다(단위, SQLite 에서도 돈다).

호출 횟수가 아니라 `fake_channel` 가게에 남은 값과 `ChannelSync` 기록을 본다."""

from __future__ import annotations

import copy
from collections.abc import Iterator
from io import StringIO
from typing import Any

import pytest
from django.conf import settings
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import transaction
from django.test import override_settings

from sandcorp_kit.commerce import catalog, channel, fake_channel, stock
from sandcorp_kit.commerce.fake_channel import FakeChannel, Shop
from sandcorp_kit.commerce.models import ChannelSync, Product, Sku
from sandcorp_kit.core import outbox, worker
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import NeedsHuman, NotFound, NotPermitted, Rejected, Transient
from sandcorp_kit.core.ext.bindings import bind
from sandcorp_kit.core.models import Outbox, Tenant
from sandcorp_kit.core.ops import system_principal
from sandcorp_kit.core.outbox import Seen
from tests.commerce_helpers import Store, open_store
from tests.payments_helpers import principal

pytestmark = pytest.mark.django_db


def _conf() -> dict[str, Any]:
    return dict(copy.deepcopy(settings.SANDCORP_KIT))


def with_channel(*, accounts: bool = False) -> override_settings:
    """모든 테넌트의 `market` 채널을 fake 로 묶는다(`accounts` 면 테넌트 바인딩용 계정만 둔다)."""
    conf = _conf()
    if accounts:
        conf["ADAPTERS"] = {
            **conf.get("ADAPTERS", {}),
            "commerce.channel": {"fake": {"default": {"ID": "fake-test", "TENANTS": "*"}}},
        }
    else:
        conf["SLOTS"] = {**conf.get("SLOTS", {}), "commerce.channel": {"market": "fake"}}
    return override_settings(SANDCORP_KIT=conf)


@pytest.fixture
def store() -> Iterator[Store]:
    fake_channel.reset()
    with with_channel():
        yield from open_store()
    fake_channel.reset()


@pytest.fixture
def unbound() -> Iterator[Store]:
    fake_channel.reset()
    yield from open_store()
    fake_channel.reset()


def keeper(tenant: Tenant) -> object:
    return principal(tenant, "commerce.stock", "commerce.product", user="keeper")


def adjust(store: Store, sku: Sku, delta: int, tenant: Tenant | None = None) -> None:
    who = keeper(tenant or store.hanbit)
    with with_tenant(tenant or store.hanbit):
        stock.adjust_stock(who, sku.pk, delta, reason="시험")  # type: ignore[arg-type]


def shop(slug: str) -> Shop:
    """그 테넌트의 가게(없으면 빈 가게)."""
    found = [value for (tenant, _), value in fake_channel.SHOPS.items() if tenant == slug]
    assert len(found) <= 1
    return found[0] if found else Shop()


def rows(tenant: Tenant) -> list[Outbox]:
    return list(Outbox.objects.filter(topic=channel.TOPIC, tenant=tenant).order_by("created_at"))


def synced(store: Store, sku: Sku, kind: str = "stock") -> ChannelSync | None:
    with with_tenant(store.hanbit):
        return ChannelSync.objects.filter(subject_type=kind, subject_id=sku.pk).first()


def run() -> worker.Tally:
    return worker.run_once("w1")


def due() -> None:
    Outbox.objects.update(due_at=now())


# --- (a) 변경하면 채널이 최신 값을 갖는다 ---------------------------------------------------


def test_stock_change_reaches_channel(store: Store) -> None:
    adjust(store, store.pen, -2)
    assert shop("hanbit").stock == {}  # 호출은 워커가 한다 — 변경 트랜잭션 안에서는 부르지 않는다
    run()
    assert shop("hanbit").stock[store.pen.pk] == 3
    assert shop("hanbit").revision[store.pen.pk] == 1
    done = synced(store, store.pen)
    assert done is not None and (done.revision, done.stock) == (1, 3)


def test_two_changes_leave_latest_value_in_channel(store: Store) -> None:
    adjust(store, store.pen, -2)
    adjust(store, store.pen, 10)
    run()
    assert shop("hanbit").stock[store.pen.pk] == 13
    done = synced(store, store.pen)
    assert done is not None and (done.revision, done.stock) == (2, 13)


def test_job_sends_value_at_send_time_not_enqueue_time(store: Store) -> None:
    adjust(store, store.pen, -2)  # rev 1 작업이 쌓인 뒤
    with with_tenant(store.hanbit):
        Sku.objects.filter(pk=store.pen.pk).update(stock=40)  # 밖에서 값이 바뀌어도 보낼 때 읽는다
    run()
    assert shop("hanbit").stock[store.pen.pk] == 40


def test_product_create_and_archive_reach_channel(store: Store) -> None:
    who = keeper(store.hanbit)
    with with_tenant(store.hanbit):
        product = catalog.create_product(who, name="가위", price=2000, stock=7)  # type: ignore[arg-type]
        sku = Sku.objects.get(product=product)
    run()
    held = shop("hanbit")
    assert held.products[product.pk].name == "가위"
    assert held.products[product.pk].status == "active"
    assert held.stock[sku.pk] == 7
    with with_tenant(store.hanbit):
        catalog.archive_product(who, product.pk)  # type: ignore[arg-type]
    run()
    assert shop("hanbit").products[product.pk].status == "archived"


def test_sku_active_change_reaches_channel(store: Store) -> None:
    with with_tenant(store.hanbit):
        catalog.set_sku_active(keeper(store.hanbit), store.pen.pk, False)  # type: ignore[arg-type]
    run()
    product = next(iter(shop("hanbit").products.values()))
    assert [(s.id, s.active) for s in product.skus] == [(store.pen.pk, False)]


def test_payload_never_carries_cost(store: Store) -> None:
    who = keeper(store.hanbit)
    with with_tenant(store.hanbit):
        product = catalog.create_product(who, name="만년필", cost=4321, price=9000, stock=1)  # type: ignore[arg-type]
    run()
    sent = shop("hanbit").products[product.pk]
    assert "cost" not in {f for f in type(sent).__dataclass_fields__}
    assert "4321" not in repr(sent)


def test_sale_deduct_reaches_channel(store: Store) -> None:
    order = store.order((store.pen, 2))
    store.pay(order)
    for _ in range(3):  # 결제 사건 배달 → 재고 차감 → 채널 작업
        run()
    assert store.stock(store.pen) == 3
    assert shop("hanbit").stock[store.pen.pk] == 3


# --- 같은 트랜잭션·멱등 --------------------------------------------------------------------


def test_rolled_back_change_leaves_no_job(store: Store) -> None:
    before = Outbox.objects.filter(topic=channel.TOPIC).count()
    with pytest.raises(RuntimeError), transaction.atomic():
        adjust(store, store.pen, -1)
        assert Outbox.objects.filter(topic=channel.TOPIC).count() == before + 1
        raise RuntimeError("되돌린다")
    assert Outbox.objects.filter(topic=channel.TOPIC).count() == before
    run()
    assert shop("hanbit").stock == {}


def test_same_revision_enqueued_twice_is_one_job(store: Store) -> None:
    adjust(store, store.pen, -1)
    with with_tenant(store.hanbit):
        channel.enqueue_stock(store.pen.pk)
        channel.enqueue_stock(store.pen.pk)
    assert len(rows(store.hanbit)) == 1


def test_unbound_channel_makes_no_jobs(unbound: Store) -> None:
    adjust(unbound, unbound.pen, -1)
    assert rows(unbound.hanbit) == []
    assert channel.bound_keys() == []


# --- (b) 응답 유실·재전달·옛 작업 -----------------------------------------------------------


def test_lost_response_then_redelivery_keeps_latest_stock(store: Store) -> None:
    adjust(store, store.pen, -2)
    fake_channel.FAULTS.lose = 1  # 채널은 반영했지만 응답이 돌아오지 않는다
    tally = run()
    assert tally.retried == 1
    assert shop("hanbit").stock[store.pen.pk] == 3
    assert synced(store, store.pen) is None  # 호출자는 반영된 줄 모른다
    due()
    run()
    assert shop("hanbit").stock[store.pen.pk] == 3
    assert shop("hanbit").revision[store.pen.pk] == 1
    done = synced(store, store.pen)
    assert done is not None and done.revision == 1
    redelivered = [c for c in fake_channel.JOURNAL if c.kind == "stock"]
    assert [c.applied for c in redelivered] == [True, False]  # 같은 revision 은 채널이 무시했다


def test_old_stock_job_retried_late_does_not_overwrite(store: Store) -> None:
    adjust(store, store.pen, -1)  # rev 1
    fake_channel.FAULTS.fail.append(Transient("채널 점검 중"))
    assert run().retried == 1
    adjust(store, store.pen, -1)  # rev 2 — 새 작업
    run()
    assert shop("hanbit").stock[store.pen.pk] == 3
    due()
    run()  # 늦게 다시 도는 옛(rev 1) 작업은 최신 값 3 을 그대로 둔다
    assert shop("hanbit").stock[store.pen.pk] == 3
    assert shop("hanbit").revision[store.pen.pk] == 2
    assert Outbox.objects.filter(topic=channel.TOPIC).exclude(status="done").count() == 0
    done = synced(store, store.pen)
    assert done is not None and (done.revision, done.stock) == (2, 3)


def test_fake_channel_ignores_revision_not_higher_than_received() -> None:
    chan = FakeChannel()
    chan.push_stock("sku", 5, 3)
    chan.push_stock("sku", 9, 2)  # 낮다
    chan.push_stock("sku", 8, 3)  # 같다
    assert chan.shop.stock == {"sku": 5}
    chan.push_stock("sku", 4, 4)
    assert chan.shop.stock == {"sku": 4}
    assert [c.applied for c in chan.calls] == [True, False, False, True]


def test_last_applied_record_never_goes_back(store: Store) -> None:
    sku = store.pen.pk
    with with_tenant(store.hanbit):
        channel._record("market", "stock", sku, 3, 30)
        channel._record("market", "stock", sku, 2, 20)  # 낮은 revision 은 덮지 않는다
        row = ChannelSync.objects.get(subject_id=sku)
        assert (row.revision, row.stock) == (3, 30)
        channel._record("market", "stock", sku, 3, 31)  # 같은 revision 은 다시 적을 수 있다
        channel._record("market", "stock", sku, 4, 40)
        assert ChannelSync.objects.filter(subject_id=sku).count() == 1
        assert ChannelSync.objects.get(subject_id=sku).revision == 4


# --- 실패 갈래: 재시도·포기·불확실 ---------------------------------------------------------


def test_transient_failure_retries_until_it_lands(store: Store) -> None:
    adjust(store, store.pen, -1)
    fake_channel.FAULTS.fail.extend([Transient("1"), Transient("2")])
    assert run().retried == 1
    due()
    assert run().retried == 1
    due()
    assert run().done >= 1
    assert shop("hanbit").stock[store.pen.pk] == 4


def test_rejected_by_channel_gives_up(store: Store) -> None:
    adjust(store, store.pen, -1)
    fake_channel.FAULTS.fail.append(Rejected("채널이 거절했다"))
    assert run().dead == 1
    assert Outbox.objects.get(topic=channel.TOPIC).status == "dead"
    assert shop("hanbit").stock == {}


def test_uncertain_failure_stops_as_unknown(store: Store) -> None:
    adjust(store, store.pen, -1)
    fake_channel.FAULTS.fail.append(NeedsHuman("채널 상태를 모른다"))
    assert run().unknown == 1
    assert Outbox.objects.get(topic=channel.TOPIC).status == "unknown"


def test_lookup_after_crash_resends_only_when_not_applied(store: Store) -> None:
    adjust(store, store.pen, -1)
    row = Outbox.objects.get(topic=channel.TOPIC)
    handler = channel.SyncHandler()
    with with_tenant(store.hanbit):
        assert handler.lookup(row) is Seen.NOT_FOUND
        channel._record("market", "stock", store.pen.pk, 1, 4)
        assert handler.lookup(row) is Seen.DONE


def test_unknown_job_kind_is_rejected(store: Store) -> None:
    with with_tenant(store.hanbit):
        outbox.enqueue(channel.TOPIC, {"kind": "price", "channel": "market"}, idempotency_key="odd")
    assert run().dead == 1


# --- (c) 채널 장애는 주문·결제를 막지 않는다 ------------------------------------------------


def test_channel_down_does_not_block_order_and_payment(store: Store) -> None:
    fake_channel.FAULTS.fail.extend([Transient("내려감")] * 50)
    order = store.order((store.pen, 1))
    store.pay(order)
    for _ in range(3):
        run()
    assert store.reload(order).status == "paid"
    assert store.stock(store.pen) == 4
    assert shop("hanbit").stock == {}  # 채널은 못 받았다 — 작업은 남아 다시 시도한다
    assert Outbox.objects.filter(topic=channel.TOPIC).exclude(status="done").exists()


def test_misconfigured_channel_does_not_block_stock_change(store: Store) -> None:
    conf = _conf()
    conf["SLOTS"] = {**conf.get("SLOTS", {}), "commerce.channel": {"market": "ghost"}}
    with override_settings(SANDCORP_KIT=conf):
        adjust(store, store.pen, -1)
        assert store.stock(store.pen) == 4
        assert len(rows(store.hanbit)) == 1
        assert run().done == 0  # 설정 오류는 워커에서 드러난다 — 재고 변경은 이미 끝났다


# --- 테넌트 격리 ---------------------------------------------------------------------------


def test_each_tenant_reaches_only_its_own_channel(store: Store) -> None:
    with with_tenant(store.dasom):
        product = Product.objects.create(name="다솜 상품", created_at=now())
        other = Sku.objects.create(product=product, name="", price=100, stock=9)
    adjust(store, store.pen, -1)
    adjust(store, other, -4, store.dasom)
    run()
    assert set(shop("hanbit").stock) == {store.pen.pk}
    assert set(shop("dasom").stock) == {other.pk}
    assert {c.tenant for c in fake_channel.JOURNAL} == {"hanbit", "dasom"}
    assert all(c.ref == store.pen.pk for c in fake_channel.JOURNAL if c.tenant == "hanbit")


def test_tenant_binding_applies_to_that_tenant_only() -> None:
    fake_channel.reset()
    with with_channel(accounts=True):
        for store in open_store():
            bind(store.hanbit, "commerce.channel", "market", "fake", "default")
            adjust(store, store.pen, -1)
            with with_tenant(store.dasom):
                assert channel.bound_keys() == []
            assert len(rows(store.hanbit)) == 1
            assert rows(store.dasom) == []
            run()
            assert shop("hanbit").stock[store.pen.pk] == 4
    fake_channel.reset()


# --- 진입점: 서비스 -------------------------------------------------------------------------


def test_resync_sends_product_and_stock_again(store: Store) -> None:
    run()
    product = store.pen.product_id
    with with_tenant(store.hanbit):
        assert channel.resync(keeper(store.hanbit), product) == 1  # type: ignore[arg-type]
    run()
    assert store.pen.pk in shop("hanbit").stock
    assert product in shop("hanbit").products


def test_resync_force_resends_same_revision(store: Store) -> None:
    adjust(store, store.pen, -1)
    run()
    fake_channel.reset()  # 채널이 값을 잃었다
    with with_tenant(store.hanbit):
        channel.resync(keeper(store.hanbit), store.pen.product_id)  # type: ignore[arg-type]
    run()
    assert shop("hanbit").stock == {}  # 반영 기록이 최신이라 재고는 건너뛴다
    with with_tenant(store.hanbit):
        channel.resync(keeper(store.hanbit), store.pen.product_id, force=True)  # type: ignore[arg-type]
    run()
    assert shop("hanbit").stock[store.pen.pk] == 4


def test_resync_refuses_without_scope_or_missing_product(store: Store) -> None:
    with with_tenant(store.hanbit):
        weak = principal(store.hanbit, "commerce.stock", user="weak")
        with pytest.raises(NotPermitted):
            channel.resync(weak, store.pen.product_id)
        with pytest.raises(NotFound):
            channel.resync(keeper(store.hanbit), "01ARZ3NDEKTSV4RRFFQ69G5FAV")  # type: ignore[arg-type]
    assert Outbox.objects.filter(topic=channel.TOPIC).count() == 0


def test_resync_without_bound_channel_is_rejected(unbound: Store) -> None:
    with with_tenant(unbound.hanbit), pytest.raises(Rejected) as caught:
        channel.resync(keeper(unbound.hanbit), unbound.pen.product_id)  # type: ignore[arg-type]
    assert caught.value.code == "no_channel"


# --- 진입점: 관리 명령 ----------------------------------------------------------------------


def command(*args: str) -> str:
    out = StringIO()
    call_command("kit_commerce", "channel", *args, stdout=out)
    return out.getvalue()


def test_command_status_and_resync(store: Store) -> None:
    adjust(store, store.pen, -2)
    run()
    text = command("status", "--tenant", "hanbit")
    assert "channels market" in text
    assert f"market stock {store.pen.pk} rev=1 stock=3" in text
    assert command("resync", "--tenant", "hanbit", "--product", store.pen.product_id).strip() == (
        f"{store.pen.product_id} jobs=1"
    )
    run()
    assert store.pen.product_id in shop("hanbit").products


def test_command_status_without_channel(unbound: Store) -> None:
    assert command("status", "--tenant", "hanbit").splitlines() == ["channels -"]


def test_command_refuses_bad_input(store: Store) -> None:
    with pytest.raises(CommandError, match="--product"):
        command("resync", "--tenant", "hanbit")
    with pytest.raises(CommandError, match="없는 테넌트"):
        command("status", "--tenant", "nowhere")
    with pytest.raises(CommandError, match=r"not_found|없다"):
        command("resync", "--tenant", "hanbit", "--product", "01ARZ3NDEKTSV4RRFFQ69G5FAV")


def test_command_resync_without_channel_is_refused(unbound: Store) -> None:
    with pytest.raises(CommandError, match="no_channel"):
        command("resync", "--tenant", "hanbit", "--product", unbound.pen.product_id)


def test_system_principal_is_operator_for_resync(store: Store) -> None:
    with with_tenant(store.hanbit):
        assert channel.resync(system_principal("cli:test", "cli"), store.pen.product_id) == 1
