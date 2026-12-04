"""포트원 V2 — 서비스·HTTP·웹훅 입구를 **실제 어댑터**로 지난다(가짜 포트원 서버 위).

토스·fake 와 같은 규칙이 포트원에도 걸리는지 본다: 조회 검증(상점·금액·결제 id), 웹훅 서명(Standard
Webhooks)·안정 id 멱등·재조회만 신뢰·다른 테넌트 격리, 환불 예약·응답 유실·중복 요청.
"""

from __future__ import annotations

import base64
import json
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest
from django.conf import settings
from django.test import Client, override_settings

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.ext.bindings import bind
from sandcorp_kit.core.ext.testing import accounts
from sandcorp_kit.payments import service
from sandcorp_kit.payments.errors import PaymentMismatch, RefundNotAllowed
from sandcorp_kit.payments.models import Payment, PaymentEvent, Refund
from sandcorp_kit.payments.portone import (
    ID_HEADER,
    SIGNATURE_HEADER,
    TIME_HEADER,
    PortoneGateway,
    sign,
)
from tests.payments_helpers import Shop, open_shop
from tests.people import login, member
from tests.portone_server import STORE, PortoneServer

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse as Response

pytestmark = pytest.mark.django_db

API_SECRET = "portone_api_SECRET_VALUE"
WEBHOOK_SECRET = "whsec_" + base64.b64encode(b"portone-flow-test-key").decode()
OPTIONS = {
    "API_SECRET": API_SECRET,
    "STORE_ID": STORE,
    "CHANNEL_KEY": "channel-key-0001",
    "WEBHOOK_SECRET": WEBHOOK_SECRET,
}
GATEWAY = "portone"
HANBIT = {"X-Tenant": "hanbit"}
SENT_AT = datetime(2026, 3, 2, 1, 0, 8, tzinfo=UTC)


@pytest.fixture
def pg(monkeypatch: pytest.MonkeyPatch) -> Iterator[PortoneServer]:
    """가짜 포트원 서버에 묶인 `portone` 계정 — 어댑터는 경계가 만들고 전송만 가짜다."""
    server = PortoneServer()
    original = PortoneGateway.__init__

    def init(
        self: PortoneGateway, options: object, *, account: object, network: object = None
    ) -> None:
        original(self, options, account=account, network=server.network)  # type: ignore[arg-type]

    monkeypatch.setattr(PortoneGateway, "__init__", init)
    adapters = accounts("payments.gateway", {"portone": OPTIONS})
    with (
        override_settings(SANDCORP_KIT={**settings.SANDCORP_KIT, "ADAPTERS": adapters}),
        use_clock(FixedClock(SENT_AT)),
    ):
        yield server


@pytest.fixture
def shop(pg: PortoneServer) -> Iterator[Shop]:
    for found in open_shop():
        for tenant in (found.hanbit, found.dasom):  # 두 학원 모두 포트원 상점을 쓴다
            bind(tenant, "payments.gateway", GATEWAY, "portone", "default")
        yield found


def start(shop: Shop, pg: PortoneServer, order: str = "o1", *, paid: bool = True) -> Payment:
    """포트원으로 결제를 시작하고(가짜 서버가 그 id 를 열고) 고객이 결제창에서 결제했다고 한다."""
    with with_tenant(shop.hanbit):
        payment = service.prepare(shop.payer(), f"order:{order}", gateway=GATEWAY).payment
    pg.watch(payment.pk)
    if paid:
        pg.pay(payment.pk, payment.amount)
    return payment


def reload(shop: Shop, payment: Payment) -> Payment:
    with with_tenant(shop.hanbit):
        return service.get_payment(shop.payer(), payment.pk)


def complete(shop: Shop, payment: Payment, **fields: str) -> Payment:
    with with_tenant(shop.hanbit):
        return service.complete(shop.payer(), payment.pk, {"paymentId": payment.pk} | fields)


# --- 결제 결과 확인 ---


def test_prepare_pins_the_portone_account_and_complete_confirms_by_lookup(
    shop: Shop, pg: PortoneServer
) -> None:
    payment = start(shop, pg)
    assert (payment.gateway, payment.adapter, payment.store_id) == (GATEWAY, "portone", STORE)
    done = complete(shop, payment, txId="tx-0001")
    assert (done.status, done.pg_tid, done.method) == ("paid", "tx-0001", "card")
    assert [op for op, _ in pg.calls] == ["fetch"]  # 승인 호출 없이 조회 한 번
    assert "홍길동" not in json.dumps(done.raw, ensure_ascii=False)


@pytest.mark.parametrize(
    ("tamper", "reason"),
    [
        (lambda s, pid: s.set_total(pid, 1000), "amount"),
        (lambda s, pid: s.set_field(pid, "storeId", "store-other"), "store_id"),
        (lambda s, pid: s.set_field(pid, "currency", "USD"), "currency"),
    ],
)
def test_a_lookup_that_does_not_match_the_server_order_is_never_paid(
    shop: Shop,
    pg: PortoneServer,
    tamper: Callable[[PortoneServer, str], object],
    reason: str,
) -> None:
    payment = start(shop, pg)
    tamper(pg, payment.pk)
    with pytest.raises(PaymentMismatch) as caught:
        complete(shop, payment)
    assert reason in caught.value.extra["reasons"]
    after = reload(shop, payment)
    assert (after.status, after.paid_at) == ("ready", None)
    assert after.mismatch == reason


def test_a_client_that_names_another_payment_never_reaches_the_pg(
    shop: Shop, pg: PortoneServer
) -> None:
    payment = start(shop, pg)
    with pytest.raises(PaymentMismatch), with_tenant(shop.hanbit):
        service.complete(shop.payer(), payment.pk, {"paymentId": "01OTHERPAYMENT00000000000"})
    assert pg.calls == []


def test_an_unfinished_payment_stays_pending(shop: Shop, pg: PortoneServer) -> None:
    payment = start(shop, pg, paid=False)
    pg.pay(payment.pk, payment.amount, status="READY")
    assert complete(shop, payment).status == "pending"


def test_http_manual_confirm_asks_the_pg_then_trusts_only_the_lookup(
    shop: Shop, pg: PortoneServer
) -> None:
    payment = start(shop, pg, paid=False)
    pg.pay(payment.pk, payment.amount, status="PAY_PENDING")
    client = login(member(shop.hanbit, "kim", "staff"))
    url = f"/kit/payments/payments/{payment.pk}/confirm"
    missing = client.post(url, data={}, content_type="application/json", headers=HANBIT)
    assert missing.status_code == 400
    assert pg.calls == []
    got = client.post(
        url, data={"payment_token": "ptoken"}, content_type="application/json", headers=HANBIT
    )
    assert (got.status_code, got.json()["status"]) == (200, "paid")
    assert [op for op, _ in pg.calls] == ["confirm", "fetch"]


# --- 웹훅 ---


def hook_body(payment_id: str, kind: str = "Transaction.Paid") -> bytes:
    data = {"storeId": STORE, "paymentId": payment_id, "transactionId": "tx-0001"}
    return json.dumps(
        {"type": kind, "timestamp": "2026-03-02T01:00:08.000Z", "data": data}
    ).encode()


def signed(
    body: bytes, webhook_id: str = "msg_1", *, secret: str = WEBHOOK_SECRET
) -> dict[str, str]:
    stamp = str(int(SENT_AT.timestamp()))
    return {
        ID_HEADER: webhook_id,
        TIME_HEADER: stamp,
        SIGNATURE_HEADER: sign(secret, webhook_id, stamp, body),
    }


def endpoint_token(tenant_slug: str) -> str:
    from sandcorp_kit.core.models import Tenant

    with with_tenant(Tenant.objects.get(slug=tenant_slug)):
        return service.create_webhook_endpoint(GATEWAY)[1]


def post_hook(token: str, body: bytes, headers: dict[str, str] | None = None) -> Response:
    return Client().post(
        f"/kit/payments/webhooks/{GATEWAY}/{token}/",
        data=body,
        content_type="application/json",
        headers=headers,
    )


def test_webhook_refetches_and_dedups_by_the_stable_webhook_id(
    shop: Shop, pg: PortoneServer
) -> None:
    payment = start(shop, pg)
    token = endpoint_token("hanbit")
    body = hook_body(payment.pk)
    first = post_hook(token, body, signed(body))
    assert (first.status_code, first.json()["status"]) == (200, "ok")
    again = post_hook(token, body, signed(body))
    assert again.json()["status"] == "duplicate"
    assert pg.fetches() == 1  # 같은 webhook-id 는 재조회 없이 버린다
    assert reload(shop, payment).status == "paid"


def test_a_new_webhook_id_refetches_but_an_unchanged_state_writes_nothing(
    shop: Shop, pg: PortoneServer
) -> None:
    payment = start(shop, pg)
    complete(shop, payment)
    version = reload(shop, payment).version
    token = endpoint_token("hanbit")
    body = hook_body(payment.pk)
    for index in range(3):
        assert post_hook(token, body, signed(body, f"msg_{index}")).status_code == 200
    assert pg.fetches() == 1 + 3
    assert reload(shop, payment).version == version  # 변화 없음 = 판 번호도 사건도 늘지 않는다


def test_webhook_signature_is_checked_before_anything_else(shop: Shop, pg: PortoneServer) -> None:
    payment = start(shop, pg)
    token = endpoint_token("hanbit")
    body = hook_body(payment.pk)
    other = "whsec_" + base64.b64encode(b"another-key").decode()
    stale = signed(body)
    stale[TIME_HEADER] = str(int(SENT_AT.timestamp()) - 600)
    stale[SIGNATURE_HEADER] = sign(WEBHOOK_SECRET, "msg_1", stale[TIME_HEADER], body)
    attempts = [
        post_hook(token, body),  # 서명 머리 없음
        post_hook(token, body, signed(body, secret=other)),  # 다른 비밀
        post_hook(token, body + b" ", signed(body)),  # 본문 변조
        post_hook(token, body, stale),  # 10분 전 시각(재전송 공격)
    ]
    for got in attempts:
        assert (got.status_code, got.json()["error"]) == (401, "invalid_signature")
        text = got.content.decode()
        assert API_SECRET not in text
        assert WEBHOOK_SECRET not in text
    assert pg.calls == []
    reasons = set(
        AuditEvent.objects.filter(action="payments.webhook").values_list(
            "meta__reason", flat=True
        )  # check_tenancy: allow
    )
    assert {"signature_missing", "signature_invalid", "timestamp_stale"} <= reasons
    assert reload(shop, payment).status == "ready"


def test_webhook_content_is_not_trusted_only_the_lookup_is(shop: Shop, pg: PortoneServer) -> None:
    """서명이 맞아도 본문이 「취소」라고 한다고 취소로 쓰지 않는다 — PG 는 아직 paid 다."""
    payment = start(shop, pg)
    complete(shop, payment)
    token = endpoint_token("hanbit")
    body = hook_body(payment.pk, "Transaction.Cancelled")
    assert post_hook(token, body, signed(body)).status_code == 200
    assert reload(shop, payment).status == "paid"


def test_cancel_before_paid_webhook_order_ends_in_the_same_state(
    shop: Shop, pg: PortoneServer
) -> None:
    payment = start(shop, pg)
    complete(shop, payment)
    pg.set_status(payment.pk, "CANCELLED")
    pg.set_total(payment.pk, payment.amount, cancelled=payment.amount)
    token = endpoint_token("hanbit")
    cancelled = hook_body(payment.pk, "Transaction.Cancelled")
    paid = hook_body(payment.pk, "Transaction.Paid")
    for index, body in enumerate((cancelled, paid, cancelled)):  # 역순·중복
        assert post_hook(token, body, signed(body, f"msg_{index}")).status_code == 200
    assert reload(shop, payment).status == "cancelled"


def test_webhook_for_a_mismatching_lookup_is_marked_not_applied(
    shop: Shop, pg: PortoneServer
) -> None:
    payment = start(shop, pg)
    pg.set_total(payment.pk, 1000)
    token = endpoint_token("hanbit")
    body = hook_body(payment.pk)
    got = post_hook(token, body, signed(body))
    assert (got.status_code, got.json()["status"]) == (200, "mismatch")
    after = reload(shop, payment)
    assert (after.status, after.mismatch) == ("ready", "amount")


def test_webhook_cannot_touch_another_tenants_payment(shop: Shop, pg: PortoneServer) -> None:
    payment = start(shop, pg)
    token = endpoint_token("dasom")
    body = hook_body(payment.pk)
    got = post_hook(token, body, signed(body))
    assert (got.status_code, got.json()["status"]) == (200, "unknown_payment")
    assert pg.fetches() == 0
    assert reload(shop, payment).status == "ready"
    assert PaymentEvent._base_manager.count() == 0  # check_tenancy: allow


def test_webhook_for_another_store_or_other_event_kind_is_ignored(
    shop: Shop, pg: PortoneServer
) -> None:
    payment = start(shop, pg)
    token = endpoint_token("hanbit")
    other_store = json.dumps(
        {"type": "Transaction.Paid", "data": {"storeId": "store-other", "paymentId": payment.pk}}
    ).encode()
    billing = json.dumps({"type": "BillingKey.Issued", "data": {"storeId": STORE}}).encode()
    for body in (other_store, billing):
        got = post_hook(token, body, signed(body))
        assert (got.status_code, got.json()["status"]) == (200, "ignored")
    assert pg.calls == []


# --- 환불 ---


def refund(shop: Shop, payment: Payment, amount: int, key: str) -> Refund:
    with with_tenant(shop.hanbit):
        return service.request_refund(
            shop.admin(), payment.pk, amount=amount, reason="고객 요청", idempotency_key=key
        )


def test_partial_refund_cancels_once_and_keeps_the_balance_honest(
    shop: Shop, pg: PortoneServer
) -> None:
    payment = start(shop, pg)
    complete(shop, payment)
    first = refund(shop, payment, 5000, "r1")
    assert first.status == "completed"
    after = reload(shop, payment)
    assert (after.status, after.cancelled_amount) == ("partial_cancelled", 5000)
    assert refund(shop, payment, 5000, "r1").pk == first.pk  # 같은 키 — 앞 결과
    assert pg.cancels(payment.pk) == 1
    with pytest.raises(RefundNotAllowed) as caught:
        refund(shop, payment, 10001, "r2")
    assert caught.value.extra["reason"] == "exceeds"
    assert pg.cancels(payment.pk) == 1
    assert refund(shop, payment, 10000, "r3").status == "completed"
    assert reload(shop, payment).status == "cancelled"


def test_refund_response_lost_stays_unknown_then_the_refetch_confirms_it(
    shop: Shop, pg: PortoneServer
) -> None:
    payment = start(shop, pg)
    complete(shop, payment)
    pg.lose_next("cancel")
    lost = refund(shop, payment, 5000, "r1")
    # 응답은 잃었지만 같은 호출 안의 재조회가 PG 취소를 확인해 확정한다
    assert lost.status == "completed"
    again = refund(shop, payment, 5000, "r1")
    assert again.pk == lost.pk
    assert pg.cancels(payment.pk) == 1  # 재요청해도 PG 취소는 한 번


def test_refund_after_the_cancel_landed_but_lookup_failed_is_not_sent_twice(
    shop: Shop, pg: PortoneServer
) -> None:
    """취소가 나간 뒤 조회가 실패해도(`Uncertain`) 예약으로 되돌려 다시 보내지 않는다."""
    payment = start(shop, pg)
    complete(shop, payment)
    pg.lose_next("cancel")
    original = pg._lookup
    broken = {"on": True}

    def flaky(payment_id: str):  # type: ignore[no-untyped-def]
        if broken["on"] and pg.cancels(payment_id):
            from sandcorp_kit.core.outbound.testing import FakeReply

            return FakeReply(503)
        return original(payment_id)

    pg._lookup = flaky  # type: ignore[method-assign]
    pg.watch(payment.pk)
    first = refund(shop, payment, 5000, "r1")
    assert first.status == "unknown"
    broken["on"] = False
    with with_tenant(shop.hanbit):
        service.refetch_open()
    assert Refund._base_manager.get(pk=first.pk).status == "completed"  # check_tenancy: allow
    assert pg.cancels(payment.pk) == 1
