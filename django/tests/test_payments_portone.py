"""포트원 V2 어댑터 — 가짜 HTTP + 문서 예시 고정본(`spec/vectors/payments/recorded/portone/`).

결제 결과 확인(조회 후 검증)·수동 승인·취소의 요청 모양(경로·인증이 그 경로에만), 응답 →
`PgSnapshot` 정규화와 마스킹(카드 번호·구매자·pgResponse 가 `raw`·repr·오류에 없다), 오류 갈래, 웹훅
서명(Standard Webhooks — 틀린 서명·낡은 시각·본문 변조 거부).
"""

from __future__ import annotations

import base64
import json
from datetime import UTC, datetime

import pytest

from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.errors import KitConfigError, Transient
from sandcorp_kit.core.ext import AccountRef, HealthStatus
from sandcorp_kit.payments.errors import (
    GatewayRejected,
    PaymentMismatch,
    Uncertain,
    WebhookRejected,
)
from sandcorp_kit.payments.gateway import WebhookRequest
from sandcorp_kit.payments.models import Payment
from sandcorp_kit.payments.portone import (
    ID_HEADER,
    SIGNATURE_HEADER,
    TIME_HEADER,
    PortoneGateway,
    sign,
)
from tests.fake_http import Answer, FakeHttp, Step
from tests.vectors import VECTORS

RECORDED = VECTORS / "payments" / "recorded" / "portone"
ORDER = "01JPORTONEORDER00000000001"
TX = "01924a3c-0000-7000-8000-00000000aaaa"
API_SECRET = "portone_api_SECRET_VALUE"
WEBHOOK_SECRET = "whsec_" + base64.b64encode(b"portone-webhook-test-key").decode()
OPTIONS = {
    "API_SECRET": API_SECRET,
    "STORE_ID": "store-test-0001",
    "CHANNEL_KEY": "channel-key-0001",
    "WEBHOOK_SECRET": WEBHOOK_SECRET,
}
ACCOUNT = AccountRef("payments.gateway", "portone", "default", "portone-test")
BASE = "https://api.portone.io"
LOOKUP = f"{BASE}/payments/{ORDER}?storeId=store-test-0001"
CANCEL = f"{BASE}/payments/{ORDER}/cancel"
CONFIRM = f"{BASE}/payments/{ORDER}/confirm"
AUTH = f"PortOne {API_SECRET}"
SENT_AT = datetime(2026, 3, 2, 1, 0, 8, tzinfo=UTC)


def recorded(name: str, status: int = 200) -> Answer:
    return Answer(status, (RECORDED / name).read_bytes())


def portone(answers: list[Step], *urls: str, **options: object) -> tuple[PortoneGateway, FakeHttp]:
    http = FakeHttp(answers).serve(*urls)
    return PortoneGateway({**OPTIONS, **options}, account=ACCOUNT, network=http.network), http


def payment(**fields: object) -> Payment:
    values: dict[str, object] = {
        "id": ORDER,
        "order_ref": "booking:1",
        "amount": 15000,
        "currency": "KRW",
        "gateway": "portone",
        "adapter": "portone",
        "account_id": "portone-test",
        "store_id": "store-test-0001",
        "created_at": datetime(2026, 3, 2, tzinfo=UTC),
    } | fields
    return Payment(**values)


# --- 결제 결과 확인 = 조회 후 검증 ---


def test_complete_looks_up_the_payment_and_normalizes() -> None:
    gateway, http = portone([recorded("payment_paid.json")], LOOKUP)
    snap = gateway.complete(payment(), {"paymentId": ORDER, "txId": TX})
    assert (snap.status, snap.amount, snap.pg_tid, snap.payment_id) == ("paid", 15000, TX, ORDER)
    assert (snap.store_id, snap.currency, snap.method) == ("store-test-0001", "KRW", "card")
    assert snap.paid_at == datetime(2026, 3, 2, 1, 0, 7, tzinfo=UTC)
    assert snap.provider_status == "PAID"
    [seen] = http.requests
    assert (seen.method, seen.url) == ("GET", LOOKUP)
    assert seen.headers["Authorization"] == AUTH


def test_complete_never_calls_a_confirm_api() -> None:
    gateway, http = portone([recorded("payment_paid.json")], LOOKUP)
    gateway.complete(payment(), {"paymentId": ORDER})
    assert [s.method for s in http.requests] == ["GET"]  # 승인 호출이 아니라 조회 한 번


@pytest.mark.parametrize(
    ("result", "reasons"),
    [
        ({"paymentId": "OTHER"}, ["payment_id"]),
        ({}, ["payment_id"]),
        ({"paymentId": ORDER, "txId": "other-tx"}, ["pg_tid"]),
    ],
)
def test_complete_rejects_a_client_result_that_does_not_match(
    result: dict[str, str], reasons: list[str]
) -> None:
    gateway, http = portone([recorded("payment_paid.json")], LOOKUP)
    with pytest.raises(PaymentMismatch) as caught:
        gateway.complete(payment(), result)
    assert caught.value.extra["reasons"].split(",") == reasons
    if "payment_id" in reasons:
        assert http.requests == []  # 어긋난 id 로는 PG 를 부르지 않는다


def test_snapshot_raw_masks_card_number_customer_and_pg_response() -> None:
    gateway, _ = portone([recorded("payment_paid.json")], LOOKUP)
    snap = gateway.fetch(payment())
    text = json.dumps(dict(snap.raw), ensure_ascii=False)
    for forbidden in (
        "123456",
        "7890",
        "홍길동",
        "customer@example.com",
        "01000000000",
        "raw-pg-body",
        "수학 심화반",
        "channel-key-0001",
        TX,
    ):
        assert forbidden not in text
    assert snap.raw["status"] == "PAID"
    assert snap.raw["method"] == "PaymentMethodCard"
    assert snap.raw["card"] == {
        "publisher": "SHINHAN",
        "issuer": "SHINHAN",
        "brand": "VISA",
        "type": "CREDIT",
        "ownerType": "PERSONAL",
    }


def test_fetch_normalizes_every_documented_state() -> None:
    gateway, _ = portone(
        [
            recorded("payment_ready.json"),
            recorded("payment_virtual_account_issued.json"),
            recorded("payment_partial_cancelled.json"),
            recorded("payment_cancelled.json"),
            recorded("payment_failed.json"),
        ],
        LOOKUP,
    )
    ready, wait, part, done, failed = (gateway.fetch(payment()) for _ in range(5))
    assert (ready.status, ready.paid_at) == ("pending", None)
    assert (wait.status, wait.method) == ("waiting_deposit", "virtual_account")
    assert (part.status, part.cancelled, [c.id for c in part.cancels]) == (
        "partial_cancelled",
        5000,
        ["cancel-0001"],
    )
    assert (done.status, done.cancelled, len(done.cancels)) == ("cancelled", 15000, 2)
    assert failed.status == "failed"


def test_cancel_pending_is_not_decided_yet() -> None:
    gateway, _ = portone([recorded("payment_cancel_pending.json")], LOOKUP)
    with pytest.raises(Uncertain):  # 취소 진행 중 — 재조회가 푼다
        gateway.fetch(payment())


def test_unknown_provider_status_is_uncertain() -> None:
    gateway, _ = portone([Answer(200, b'{"status": "SOMETHING_NEW", "id": "x"}')], LOOKUP)
    with pytest.raises(Uncertain):
        gateway.fetch(payment())


def test_fetch_not_found_maps_to_the_service_code() -> None:
    gateway, _ = portone([recorded("error_not_found.json", 404)], LOOKUP)
    with pytest.raises(GatewayRejected) as caught:
        gateway.fetch(payment())
    assert caught.value.pg_code == "NOT_FOUND_PAYMENT"


# --- 수동 승인 ---


def test_confirm_manual_confirms_then_looks_up_instead_of_trusting_the_answer() -> None:
    gateway, http = portone(
        [recorded("confirm_ok.json"), recorded("payment_paid.json")], CONFIRM, LOOKUP
    )
    snap = gateway.confirm_manual(payment(), "ptoken-1")
    assert snap.status == "paid"
    confirm, lookup = http.requests
    assert (confirm.method, confirm.url) == ("POST", CONFIRM)
    assert json.loads(confirm.body) == {"storeId": "store-test-0001", "paymentToken": "ptoken-1"}
    assert (lookup.method, lookup.url) == ("GET", LOOKUP)
    assert confirm.headers["Authorization"] == lookup.headers["Authorization"] == AUTH
    assert confirm.headers["Idempotency-Key"].startswith('"kit-')
    assert "Idempotency-Key" not in lookup.headers  # 조회(GET)에는 싣지 않는다


def test_confirm_manual_without_a_token_never_calls_pg() -> None:
    gateway, http = portone([], CONFIRM)
    with pytest.raises(PaymentMismatch):
        gateway.confirm_manual(payment(), "")
    assert http.requests == []


def test_confirm_manual_loses_response_is_uncertain() -> None:
    gateway, _ = portone([Answer(500)], CONFIRM)
    with pytest.raises(Uncertain):
        gateway.confirm_manual(payment(), "ptoken-1")


# --- 취소 ---


def test_cancel_sends_amount_reason_and_the_cancellable_balance() -> None:
    gateway, http = portone(
        [recorded("cancel_succeeded.json"), recorded("payment_partial_cancelled.json")],
        CANCEL,
        LOOKUP,
    )
    snap = gateway.cancel(payment(pg_tid=TX), 5000, "고객 요청", "refund-1")
    assert (snap.status, snap.cancelled) == ("partial_cancelled", 5000)
    cancel, _ = http.requests
    assert (cancel.method, cancel.url) == ("POST", CANCEL)
    assert json.loads(cancel.body) == {
        "storeId": "store-test-0001",
        "reason": "고객 요청",
        "amount": 5000,
        "currentCancellableAmount": 15000,
    }
    key = cancel.headers["Idempotency-Key"]
    assert key.startswith('"kit-') and key.endswith('"') and 16 <= len(key) - 2 <= 256  # RFC 8941
    assert "refund-1" not in key  # 환불 멱등 키 원문이 아니라 해시다


def test_cancel_idempotency_key_is_stable_per_refund_and_differs_between_refunds() -> None:
    gateway, http = portone(
        [recorded("cancel_succeeded.json"), recorded("payment_partial_cancelled.json")] * 3,
        CANCEL,
        LOOKUP,
    )
    gateway.cancel(payment(pg_tid=TX), 5000, "고객 요청", "refund-1")
    gateway.cancel(payment(pg_tid=TX), 5000, "고객 요청", "refund-1")  # 같은 환불의 재전송
    gateway.cancel(payment(pg_tid=TX), 5000, "고객 요청", "refund-2")
    cancels = [r for r in http.requests if r.method == "POST"]
    keys = [r.headers["Idempotency-Key"] for r in cancels]
    assert keys[0] == keys[1] != keys[2]


def test_cancellable_balance_subtracts_what_was_already_cancelled() -> None:
    gateway, http = portone(
        [recorded("cancel_succeeded.json"), recorded("payment_cancelled.json")], CANCEL, LOOKUP
    )
    gateway.cancel(payment(cancelled_amount=5000), 10000, "", "refund-2")
    assert json.loads(http.requests[0].body)["currentCancellableAmount"] == 10000
    assert json.loads(http.requests[0].body)["reason"] == "환불"


def test_cancel_lookup_failure_after_the_cancel_landed_is_uncertain_not_transient() -> None:
    """취소는 이미 났다 — 조회만 실패했다고 「요청이 안 나감」으로 돌려 다시 보내면 안 된다."""
    gateway, _ = portone([recorded("cancel_succeeded.json"), Answer(503)], CANCEL, LOOKUP)
    with pytest.raises(Uncertain):
        gateway.cancel(payment(pg_tid=TX), 5000, "x", "refund-1")


def test_cancel_exceed_and_already_cancelled_are_rejected_with_code() -> None:
    gateway, _ = portone(
        [recorded("error_cancel_amount.json", 409), recorded("error_already_cancelled.json", 409)],
        CANCEL,
    )
    with pytest.raises(GatewayRejected) as exceed:
        gateway.cancel(payment(), 99999, "x", "k")
    assert exceed.value.pg_code == "CANCEL_AMOUNT_EXCEEDS_CANCELLABLE_AMOUNT"
    with pytest.raises(GatewayRejected) as again:
        gateway.cancel(payment(), 5000, "x", "k")
    assert again.value.pg_code == "ALREADY_CANCELED_PAYMENT"


# --- 오류 갈래 ---


def test_write_loses_response_is_uncertain_but_read_is_transient() -> None:
    gateway, _ = portone([Answer(500), Answer(503)], CANCEL, LOOKUP)
    with pytest.raises(Uncertain):
        gateway.cancel(payment(), 5000, "x", "k")
    with pytest.raises(Transient):
        gateway.fetch(payment())


def test_cut_before_request_is_transient_after_is_uncertain() -> None:
    gateway, _ = portone(["connect", "body"], CANCEL)
    with pytest.raises(Transient):
        gateway.cancel(payment(), 5000, "x", "k")
    with pytest.raises(Uncertain):
        gateway.cancel(payment(), 5000, "x", "k")


def test_auth_failure_is_config_error_and_does_not_leak_key() -> None:
    gateway, _ = portone([recorded("error_unauthorized.json", 401)], LOOKUP)
    with pytest.raises(KitConfigError) as caught:
        gateway.fetch(payment())
    assert API_SECRET not in str(caught.value)


def test_rate_limit_is_transient() -> None:
    gateway, _ = portone([Answer(429)], LOOKUP)
    with pytest.raises(Transient):
        gateway.fetch(payment())


def test_api_secret_only_travels_to_its_exact_request() -> None:
    gateway, http = portone(
        [
            recorded("payment_paid.json"),
            recorded("cancel_succeeded.json"),
            recorded("payment_paid.json"),
        ],
        LOOKUP,
        CANCEL,
    )
    gateway.fetch(payment())
    gateway.cancel(payment(), 5000, "x", "k")
    assert [(s.method, s.url) for s in http.requests] == [
        ("GET", LOOKUP),
        ("POST", CANCEL),
        ("GET", LOOKUP),
    ]
    assert all(s.headers["Authorization"] == AUTH for s in http.requests)


def test_repr_and_str_do_not_show_credentials() -> None:
    gateway, _ = portone([], LOOKUP)
    shown = repr(gateway) + str(gateway) + repr(gateway.account)
    assert API_SECRET not in shown
    assert WEBHOOK_SECRET not in shown


def test_prepare_returns_public_keys_only() -> None:
    gateway, _ = portone([], LOOKUP)
    params = gateway.prepare(payment(name="수강료"))
    assert (params.payment_id, params.amount, params.store_id) == (ORDER, 15000, "store-test-0001")
    assert params.client_key == "channel-key-0001"
    assert API_SECRET not in repr(params)
    assert WEBHOOK_SECRET not in repr(params)


def test_health_ok_on_404_down_on_401() -> None:
    probe = f"{BASE}/payments/kit-health-probe?storeId=store-test-0001"
    gateway, _ = portone([recorded("error_not_found.json", 404)], probe)
    assert gateway.health().status == HealthStatus.OK
    gateway, _ = portone([recorded("error_unauthorized.json", 401)], probe)
    assert gateway.health().status == HealthStatus.DOWN
    gateway, _ = portone([Answer(429)], probe)
    assert gateway.health().status == HealthStatus.DEGRADED


# --- 웹훅(Standard Webhooks) ---


def signed(
    body: bytes, *, webhook_id: str = "msg_1", secret: str = WEBHOOK_SECRET
) -> WebhookRequest:
    stamp = str(int(SENT_AT.timestamp()))
    return WebhookRequest(
        {
            ID_HEADER: webhook_id,
            TIME_HEADER: stamp,
            SIGNATURE_HEADER: sign(secret, webhook_id, stamp, body),
        },
        body,
    )


@pytest.fixture(autouse=True)
def _clock() -> object:
    with use_clock(FixedClock(SENT_AT)):
        yield


def test_webhook_reads_signal_and_keeps_the_stable_id() -> None:
    gateway, _ = portone([], LOOKUP)
    event = gateway.verify_webhook(signed((RECORDED / "webhook_paid.json").read_bytes()))
    assert (event.kind, event.payment_id, event.event_id) == ("Transaction.Paid", ORDER, "msg_1")
    assert event.pg_tid == TX


def test_webhook_accepts_any_of_several_listed_signatures() -> None:
    gateway, _ = portone([], LOOKUP)
    body = (RECORDED / "webhook_paid.json").read_bytes()
    request = signed(body)
    headers = {**request.headers, SIGNATURE_HEADER: "v1,AAAA " + request.headers[SIGNATURE_HEADER]}
    assert gateway.verify_webhook(WebhookRequest(headers, body)).payment_id == ORDER


@pytest.mark.parametrize("missing", [ID_HEADER, TIME_HEADER, SIGNATURE_HEADER])
def test_webhook_without_signature_headers_is_rejected(missing: str) -> None:
    gateway, _ = portone([], LOOKUP)
    request = signed((RECORDED / "webhook_paid.json").read_bytes())
    headers = {k: v for k, v in request.headers.items() if k != missing}
    with pytest.raises(WebhookRejected) as caught:
        gateway.verify_webhook(WebhookRequest(headers, request.body))
    assert caught.value.reason == "signature_missing"


def test_webhook_with_a_wrong_secret_or_changed_body_is_rejected() -> None:
    gateway, _ = portone([], LOOKUP)
    body = (RECORDED / "webhook_paid.json").read_bytes()
    other = "whsec_" + base64.b64encode(b"another-key").decode()
    with pytest.raises(WebhookRejected) as wrong:
        gateway.verify_webhook(signed(body, secret=other))
    assert wrong.value.reason == "signature_invalid"
    request = signed(body)
    with pytest.raises(WebhookRejected) as changed:
        gateway.verify_webhook(WebhookRequest(request.headers, body.replace(b"Paid", b"Cancelled")))
    assert changed.value.reason == "signature_invalid"
    forged_id = {**request.headers, ID_HEADER: "msg_other"}
    with pytest.raises(WebhookRejected):  # 서명은 id 에도 묶인다
        gateway.verify_webhook(WebhookRequest(forged_id, body))


def test_webhook_outside_the_time_window_is_rejected() -> None:
    gateway, _ = portone([], LOOKUP)
    body = (RECORDED / "webhook_paid.json").read_bytes()
    request = signed(body)
    late = FixedClock(datetime(2026, 3, 2, 1, 6, 0, tzinfo=UTC))
    with use_clock(late), pytest.raises(WebhookRejected) as caught:
        gateway.verify_webhook(request)
    assert caught.value.reason == "timestamp_stale"
    with use_clock(FixedClock(datetime(2026, 3, 2, 1, 4, 0, tzinfo=UTC))):
        assert gateway.verify_webhook(request).payment_id == ORDER  # 5분 안은 받는다
    bad = WebhookRequest({**request.headers, TIME_HEADER: "soon"}, body)
    with pytest.raises(WebhookRejected) as garbled:
        gateway.verify_webhook(bad)
    assert garbled.value.reason == "timestamp_invalid"


def test_webhook_unrelated_kind_and_other_store_are_ignored_after_verification() -> None:
    gateway, _ = portone([], LOOKUP)
    assert (
        gateway.verify_webhook(
            signed((RECORDED / "webhook_unrelated.json").read_bytes())
        ).payment_id
        == ""
    )
    other_store = json.dumps(
        {"type": "Transaction.Paid", "data": {"storeId": "store-other", "paymentId": ORDER}}
    ).encode()
    assert gateway.verify_webhook(signed(other_store)).payment_id == ""


def test_webhook_malformed_body_is_rejected_after_signature() -> None:
    gateway, _ = portone([], LOOKUP)
    with pytest.raises(WebhookRejected) as caught:
        gateway.verify_webhook(signed(b"not json"))
    assert caught.value.reason == "malformed"


def test_webhook_secret_is_required_and_must_be_well_formed() -> None:
    assert "WEBHOOK_SECRET" in PortoneGateway.required_options
    gateway, _ = portone([], LOOKUP, WEBHOOK_SECRET="whsec_!!!not-base64")
    with pytest.raises(KitConfigError):
        gateway.verify_webhook(
            WebhookRequest(
                {
                    ID_HEADER: "m",
                    TIME_HEADER: str(int(SENT_AT.timestamp())),
                    SIGNATURE_HEADER: "v1,x",
                },
                b"{}",
            )
        )
