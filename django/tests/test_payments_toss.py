"""토스 어댑터 — 가짜 HTTP + 문서 예시 고정본(`spec/vectors/payments/recorded/toss/`).

결제 승인·재조회·취소의 요청 모양(경로·멱등 키·Basic 인증이 그 경로에만), 응답 → `PgSnapshot`
정규화와 마스킹(카드 번호·secret 이 `raw`·repr·오류에 없다), 오류 갈래(4xx·401·429·5xx·끊김),
웹훅 서명·종류.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from datetime import UTC, datetime

import pytest

from sandcorp_kit.core.errors import FeatureUnavailable, KitConfigError, Transient
from sandcorp_kit.core.ext import AccountRef, HealthStatus
from sandcorp_kit.payments.errors import (
    GatewayRejected,
    PaymentMismatch,
    Uncertain,
    WebhookRejected,
)
from sandcorp_kit.payments.gateway import WebhookRequest
from sandcorp_kit.payments.models import Payment
from sandcorp_kit.payments.toss import (
    SIGNATURE_HEADER,
    TIME_HEADER,
    TossGateway,
)
from tests.fake_http import Answer, FakeHttp, Step
from tests.vectors import VECTORS

RECORDED = VECTORS / "payments" / "recorded" / "toss"
ORDER = "01JTOSSORDER00000000000001"
KEY = "tgen_20260302100005aBcDe"
SECRET = "test_sk_SECRET_VALUE"
OPTIONS = {"SECRET_KEY": SECRET, "CLIENT_KEY": "test_ck_PUBLIC", "MERCHANT_ID": "tvivarepublica"}
ACCOUNT = AccountRef("payments.gateway", "toss", "default", "toss-test")
BASE = "https://api.tosspayments.com"
CONFIRM = f"{BASE}/v1/payments/confirm"
ORDER_URL = f"{BASE}/v1/payments/orders/{ORDER}"
CANCEL = f"{BASE}/v1/payments/{KEY}/cancel"
BASIC = "Basic " + base64.b64encode(f"{SECRET}:".encode()).decode()


def recorded(name: str, status: int = 200) -> Answer:
    return Answer(status, (RECORDED / name).read_bytes())


def toss(answers: list[Step], *urls: str, **options: object) -> tuple[TossGateway, FakeHttp]:
    http = FakeHttp(answers).serve(*urls)
    return TossGateway({**OPTIONS, **options}, account=ACCOUNT, network=http.network), http


def payment(**fields: object) -> Payment:
    values: dict[str, object] = {
        "id": ORDER,
        "order_ref": "booking:1",
        "amount": 15000,
        "currency": "KRW",
        "gateway": "toss",
        "adapter": "toss",
        "account_id": "toss-test",
        "created_at": datetime(2026, 3, 2, tzinfo=UTC),
    } | fields
    return Payment(**values)


def client_result(**fields: str) -> dict[str, str]:
    return {"paymentKey": KEY, "orderId": ORDER, "amount": "15000"} | fields


# --- 승인 ---


def test_complete_confirms_and_normalizes() -> None:
    gateway, http = toss(
        [recorded("payment_done.json"), recorded("payment_done.json")], CONFIRM, ORDER_URL
    )
    snap = gateway.complete(payment(), client_result())
    assert (snap.status, snap.amount, snap.pg_tid, snap.payment_id) == ("paid", 15000, KEY, ORDER)
    assert snap.store_id == "tvivarepublica"
    assert snap.method == "카드"
    assert snap.paid_at == datetime.fromisoformat("2026-03-02T10:00:05+09:00")
    assert snap.provider_status == "DONE"
    seen, looked = http.requests
    assert (seen.method, seen.url) == ("POST", CONFIRM)
    assert json.loads(seen.body) == {"paymentKey": KEY, "orderId": ORDER, "amount": 15000}
    assert seen.headers["Authorization"] == BASIC
    assert seen.headers["Idempotency-Key"] == f"confirm-{ORDER}"
    assert (looked.method, looked.url) == ("GET", ORDER_URL)  # 승인 응답을 믿지 않고 재조회로 확정


def test_snapshot_raw_masks_card_number_and_secret() -> None:
    gateway, _ = toss(
        [recorded("payment_done.json"), recorded("payment_done.json")], CONFIRM, ORDER_URL
    )
    snap = gateway.complete(payment(), client_result())
    text = json.dumps(dict(snap.raw), ensure_ascii=False)
    for forbidden in ("43301234", "ps_FAKE_SECRET", "approveNo", "orderName", "수강료"):
        assert forbidden not in text
    assert snap.raw["status"] == "DONE"
    assert snap.raw["card"] == {
        "issuerCode": "61",
        "acquirerCode": "31",
        "cardType": "신용",
        "ownerType": "개인",
        "installmentPlanMonths": 0,
    }


@pytest.mark.parametrize(
    ("override", "reasons"),
    [
        ({"orderId": "OTHER"}, ["payment_id"]),
        ({"amount": "1"}, ["amount"]),
        ({"paymentKey": ""}, ["pg_tid"]),
        ({"orderId": "OTHER", "amount": "1"}, ["payment_id", "amount"]),
    ],
)
def test_complete_checks_client_result_before_calling_pg(
    override: dict[str, str], reasons: list[str]
) -> None:
    gateway, http = toss([], CONFIRM)
    with pytest.raises(PaymentMismatch) as caught:
        gateway.complete(payment(), client_result(**override))
    assert caught.value.extra["reasons"].split(",") == reasons
    assert http.requests == []  # 어긋난 결과로는 PG 를 부르지 않는다


def test_complete_trusts_the_refetch_not_the_write_response() -> None:
    """승인 응답이 done 이어도 곧바로 한 재조회가 취소됨이면 취소됨이 확정이다(PG 가 정본)."""
    gateway, http = toss(
        [recorded("payment_done.json"), recorded("payment_cancelled.json")], CONFIRM, ORDER_URL
    )
    snap = gateway.complete(payment(), client_result())
    assert (snap.status, snap.cancelled) == ("cancelled", 15000)
    assert [s.method for s in http.requests] == ["POST", "GET"]


def test_complete_refetch_failure_after_the_write_is_uncertain_not_transient() -> None:
    """승인은 이미 났을 수 있다 — 재조회만 실패했다고 「요청이 안 나감」으로 돌리면 안 된다."""
    gateway, _ = toss([recorded("payment_done.json"), Answer(503)], CONFIRM, ORDER_URL)
    with pytest.raises(Uncertain):
        gateway.complete(payment(), client_result())


def test_complete_already_processed_is_rejected_with_code() -> None:
    gateway, _ = toss([recorded("error_already_processed.json", 400)], CONFIRM)
    with pytest.raises(GatewayRejected) as caught:
        gateway.complete(payment(), client_result())
    assert caught.value.pg_code == "ALREADY_PROCESSED_PAYMENT"


# --- 재조회·정규화 ---


def test_fetch_waiting_deposit_and_partial_cancel() -> None:
    gateway, http = toss(
        [
            recorded("payment_waiting_deposit.json"),
            recorded("payment_partial_cancelled.json"),
            recorded("payment_cancelled.json"),
        ],
        ORDER_URL,
    )
    wait = gateway.fetch(payment())
    assert (wait.status, wait.method, wait.paid_at) == ("waiting_deposit", "가상계좌", None)
    part = gateway.fetch(payment())
    assert (part.status, part.cancelled) == ("partial_cancelled", 5000)
    assert part.cancels[0].id == "txrd_cancel0000000000000000001"
    assert part.cancels[0].reason == "고객 요청"
    whole = gateway.fetch(payment())
    assert (whole.status, whole.cancelled) == ("cancelled", 15000)
    assert [s.method for s in http.requests] == ["GET"] * 3
    assert all(s.body == b"" for s in http.requests)


def test_unknown_provider_status_is_uncertain() -> None:
    body = json.dumps({"orderId": ORDER, "status": "SOMETHING_NEW", "totalAmount": 1})
    gateway, _ = toss([Answer(200, body.encode())], ORDER_URL)
    with pytest.raises(Uncertain):
        gateway.fetch(payment())


def test_fetch_not_found_is_rejected_with_code() -> None:
    gateway, _ = toss([recorded("error_not_found.json", 404)], ORDER_URL)
    with pytest.raises(GatewayRejected) as caught:
        gateway.fetch(payment())
    assert caught.value.pg_code == "NOT_FOUND_PAYMENT"


# --- 취소 ---


def test_cancel_sends_amount_reason_and_idempotency_key() -> None:
    gateway, http = toss(
        [recorded("payment_partial_cancelled.json"), recorded("payment_partial_cancelled.json")],
        CANCEL,
        ORDER_URL,
    )
    snap = gateway.cancel(payment(pg_tid=KEY), 5000, "고객 요청", "refund-key-1")
    assert (snap.status, snap.cancelled) == ("partial_cancelled", 5000)
    seen, looked = http.requests
    assert (looked.method, looked.url) == ("GET", ORDER_URL)  # 취소 응답도 재조회로 확정
    assert (seen.method, seen.url) == ("POST", CANCEL)
    assert json.loads(seen.body) == {"cancelReason": "고객 요청", "cancelAmount": 5000}
    assert seen.headers["Idempotency-Key"] == "refund-key-1"
    assert seen.headers["Authorization"] == BASIC


def test_cancel_refetch_failure_after_the_write_is_uncertain_not_transient() -> None:
    gateway, _ = toss([recorded("payment_partial_cancelled.json"), Answer(503)], CANCEL, ORDER_URL)
    with pytest.raises(Uncertain):
        gateway.cancel(payment(pg_tid=KEY), 5000, "x", "refund-key-1")


def test_cancel_without_pg_tid_never_calls_pg() -> None:
    gateway, http = toss([], CANCEL)
    with pytest.raises(GatewayRejected):
        gateway.cancel(payment(), 5000, "x", "k")
    assert http.requests == []


def test_cancel_exceed_amount_is_rejected_with_code() -> None:
    gateway, _ = toss([recorded("error_exceed_cancel_amount.json", 400)], CANCEL)
    with pytest.raises(GatewayRejected) as caught:
        gateway.cancel(payment(pg_tid=KEY), 99999, "x", "k")
    assert caught.value.pg_code == "EXCEED_CANCEL_AMOUNT"


# --- 오류 갈래 ---


def test_write_loses_response_is_uncertain_but_read_is_transient() -> None:
    gateway, _ = toss([Answer(500), Answer(503)], CONFIRM, ORDER_URL)
    with pytest.raises(Uncertain):
        gateway.complete(payment(), client_result())
    with pytest.raises(Transient):
        gateway.fetch(payment())


def test_cut_after_request_sent_is_uncertain_before_is_transient() -> None:
    gateway, _ = toss(["connect", "body"], CONFIRM)
    with pytest.raises(Transient):  # 요청 전 실패 — 효과 없음
        gateway.complete(payment(), client_result())
    with pytest.raises(Uncertain):  # 응답 본문 도중 끊김 — 효과를 모른다
        gateway.complete(payment(), client_result())


def test_auth_failure_is_config_error_and_does_not_leak_key() -> None:
    gateway, _ = toss([recorded("error_unauthorized.json", 401)], ORDER_URL)
    with pytest.raises(KitConfigError) as caught:
        gateway.fetch(payment())
    assert SECRET not in str(caught.value)
    assert BASIC not in str(caught.value)


def test_rate_limit_is_transient() -> None:
    gateway, _ = toss([Answer(429)], ORDER_URL)
    with pytest.raises(Transient):
        gateway.fetch(payment())


def test_secret_key_only_travels_to_its_exact_path() -> None:
    """Basic 인증은 호출 하나의 정확한 (메서드, 경로)에만 실린다 — 호출마다 새 전송기."""
    done: list[Step] = [recorded("payment_done.json")] * 3
    gateway, http = toss(done, CONFIRM, ORDER_URL)
    gateway.complete(payment(), client_result())  # 승인 → 재조회
    gateway.fetch(payment())
    assert [s.url for s in http.requests] == [CONFIRM, ORDER_URL, ORDER_URL]
    assert all(s.headers["Authorization"] == BASIC for s in http.requests)


def test_repr_and_str_do_not_show_credentials() -> None:
    gateway, _ = toss([], CONFIRM)
    shown = repr(gateway) + str(gateway) + repr(gateway.account)
    assert SECRET not in shown


def test_confirm_manual_is_unavailable() -> None:
    gateway, _ = toss([], CONFIRM)
    with pytest.raises(FeatureUnavailable):
        gateway.confirm_manual(payment(), "token")


def test_prepare_returns_public_keys_only() -> None:
    gateway, _ = toss([], CONFIRM)
    params = gateway.prepare(payment(name="수강료"))
    assert (params.payment_id, params.amount, params.store_id) == (ORDER, 15000, "tvivarepublica")
    assert params.client_key == "test_ck_PUBLIC"
    assert SECRET not in repr(params)


# --- 상태 점검 ---


def test_health_ok_on_404_down_on_401() -> None:
    probe = f"{BASE}/v1/payments/orders/kit-health-probe"
    gateway, _ = toss([recorded("error_not_found.json", 404)], probe)
    assert gateway.health().status == HealthStatus.OK
    gateway, _ = toss([recorded("error_unauthorized.json", 401)], probe)
    assert gateway.health().status == HealthStatus.DOWN
    gateway, _ = toss([Answer(429)], probe)
    assert gateway.health().status == HealthStatus.DEGRADED


# --- 웹훅 ---


def sign(secret: str, body: bytes, at: str = "2026-03-02T10:00:06Z") -> dict[str, str]:
    digest = hmac.new(secret.encode(), body + b":" + at.encode(), hashlib.sha256).digest()
    return {SIGNATURE_HEADER: "v1:" + base64.b64encode(digest).decode(), TIME_HEADER: at}


def hook(body: bytes, headers: dict[str, str] | None = None) -> WebhookRequest:
    return WebhookRequest(headers or {}, body)


def test_webhook_without_secret_option_reads_signal() -> None:
    gateway, _ = toss([], CONFIRM)
    body = (RECORDED / "webhook_status_changed.json").read_bytes()
    event = gateway.verify_webhook(hook(body))
    assert (event.kind, event.payment_id, event.event_id, event.pg_tid) == (
        "PAYMENT_STATUS_CHANGED",
        ORDER,
        None,
        KEY,
    )


def test_webhook_event_id_is_kept_when_present() -> None:
    gateway, _ = toss([], CONFIRM)
    payload = json.loads((RECORDED / "webhook_status_changed.json").read_bytes())
    payload["eventId"] = "evt-1"
    assert gateway.verify_webhook(hook(json.dumps(payload).encode())).event_id == "evt-1"


def test_webhook_unrelated_kind_is_ignored() -> None:
    gateway, _ = toss([], CONFIRM)
    event = gateway.verify_webhook(hook((RECORDED / "webhook_unrelated.json").read_bytes()))
    assert event.payment_id == ""


@pytest.mark.parametrize("body", [b"not json", b"[]", b'"x"'])
def test_webhook_malformed_is_rejected(body: bytes) -> None:
    gateway, _ = toss([], CONFIRM)
    with pytest.raises(WebhookRejected) as caught:
        gateway.verify_webhook(hook(body))
    assert caught.value.reason == "malformed"


def test_webhook_signature_checked_over_raw_bytes() -> None:
    gateway, _ = toss([], CONFIRM, WEBHOOK_SECRET="whsec")
    body = (RECORDED / "webhook_status_changed.json").read_bytes()
    assert gateway.verify_webhook(hook(body, sign("whsec", body))).payment_id == ORDER
    with pytest.raises(WebhookRejected) as missing:
        gateway.verify_webhook(hook(body))
    assert missing.value.reason == "signature_missing"
    with pytest.raises(WebhookRejected) as wrong:
        gateway.verify_webhook(hook(body, sign("other", body)))
    assert wrong.value.reason == "signature_invalid"
    with pytest.raises(WebhookRejected):  # 본문을 한 바이트라도 바꾸면 거부
        gateway.verify_webhook(hook(body + b" ", sign("whsec", body)))
    with pytest.raises(WebhookRejected):  # 전송 시각이 서명 밖이면 거부
        gateway.verify_webhook(
            hook(body, sign("whsec", body) | {TIME_HEADER: "2026-03-02T10:00:07Z"})
        )
