"""결제 입구 — HTTP(시작·승인·수동 승인·조회)·웹훅·관리 명령·주기 작업.

규칙은 서비스 한 곳(`test_payments_service.py`)에 있고, 여기서는 **모든 입구**가 같은 규칙을
지나는지 본다: 인증·스코프·테넌트 격리·서명·본문 크기·멱등·재조회. 웹훅 계정은 `WEBHOOK_SECRET`
이 있는 fake 계정이다.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from collections.abc import Iterator
from datetime import UTC, datetime
from io import StringIO
from types import ModuleType
from typing import TYPE_CHECKING

import pytest
from django.conf import settings
from django.core.management import CommandError, call_command
from django.test import Client, override_settings
from django.urls import include
from django.urls import path as url_path
from ninja import NinjaAPI

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.core.api import install
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.ext.testing import accounts
from sandcorp_kit.jobs.registry import JobContext
from sandcorp_kit.payments import fake, service
from sandcorp_kit.payments.http import webhook_router
from sandcorp_kit.payments.models import Payment, PaymentEvent, WebhookEndpoint
from sandcorp_kit.payments.webhooks import MAX_BODY
from tests.payments_helpers import GATEWAY, Shop, open_shop
from tests.people import login, member

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse as Response

pytestmark = pytest.mark.django_db

PG = fake.PG
ACCOUNT = "fake-test"  # `accounts()` 의 계정 ID — 가짜 PG 주문의 계정 칸
SECRET = "whsec-test"
HANBIT = {"X-Tenant": "hanbit"}
DASOM = {"X-Tenant": "dasom"}

ONE = NinjaAPI(urls_namespace="pay-one", docs_url=None)
TWO = NinjaAPI(urls_namespace="pay-two", docs_url=None)
for _api, _prefix in ((ONE, "one/"), (TWO, "two/")):
    install(_api)
    _api.add_router(_prefix, webhook_router())
MOUNTED_TWICE = ModuleType("kit_payments_mounted_twice")
MOUNTED_TWICE.urlpatterns = [  # type: ignore[attr-defined]
    url_path("", ONE.urls),
    url_path("o/", include(([url_path("", TWO.urls)], "outer"))),
]


@pytest.fixture(autouse=True)
def _accounts() -> Iterator[None]:
    options = {"ADAPTERS": accounts("payments.gateway", {"fake": {"WEBHOOK_SECRET": SECRET}})}
    with override_settings(SANDCORP_KIT={**settings.SANDCORP_KIT, **options}):
        yield


@pytest.fixture
def shop() -> Iterator[Shop]:
    yield from open_shop()


def api(client: Client, path: str, data: object, headers: dict[str, str]) -> Response:
    return client.post(path, data=data, content_type="application/json", headers=headers)


def signed(body: bytes, secret: str = SECRET) -> dict[str, str]:
    digest = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return {"X-Fake-Signature": digest}


def hook_body(
    order_id: str, event_id: str | None = None, kind: str = "PAYMENT_STATUS_CHANGED"
) -> bytes:
    payload: dict[str, object] = {
        "eventType": kind,
        "data": {"orderId": order_id, "status": "DONE"},
    }
    if event_id:
        payload["eventId"] = event_id
    return json.dumps(payload).encode()


def token_for(tenant_slug: str) -> tuple[WebhookEndpoint, str]:
    from sandcorp_kit.core.models import Tenant

    with with_tenant(Tenant.objects.get(slug=tenant_slug)):
        return service.create_webhook_endpoint(GATEWAY)


def post_hook(
    token: str, body: bytes, headers: dict[str, str] | None = None, *, gateway: str = GATEWAY
) -> Response:
    return Client().post(
        f"/kit/payments/webhooks/{gateway}/{token}/",
        data=body,
        content_type="application/json",
        headers=headers,
    )


def paid_in_pg(shop: Shop, order: str = "o1", amount: int = 15000) -> Payment:
    payment = shop.start(order)
    PG.pay(payment.pk, amount, account=ACCOUNT)
    return payment


# --- HTTP: 시작·승인·조회 ---


def test_http_flow_prepare_complete_detail(shop: Shop) -> None:
    client = login(member(shop.hanbit, "kim", "staff"))
    made = api(
        client, "/kit/payments/prepare", {"order_ref": "order:o1", "gateway": GATEWAY}, HANBIT
    )
    assert made.status_code == 201
    body = made.json()
    assert body["payment"]["amount"] == 15000
    assert body["checkout"]["amount"] == 15000
    assert "pg_tid" not in body["payment"]
    pid = body["payment"]["id"]

    forged = api(
        client,
        f"/kit/payments/payments/{pid}/complete",
        {"orderId": pid, "amount": "1", "paymentKey": "k"},
        HANBIT,
    )
    assert (forged.status_code, forged.json()["error"]) == (409, "payment_mismatch")

    ok = api(
        client,
        f"/kit/payments/payments/{pid}/complete",
        {"orderId": pid, "amount": 15000, "paymentKey": "k"},
        HANBIT,
    )
    assert (ok.status_code, ok.json()["status"]) == (200, "paid")
    shown = client.get(f"/kit/payments/payments/{pid}", headers=HANBIT)
    assert shown.json()["status"] == "paid"


def test_http_requires_login_and_scope(shop: Shop) -> None:
    payment = shop.start("o1")
    anonymous = Client()
    for method, path in (
        ("post", "/kit/payments/prepare"),
        ("post", f"/kit/payments/payments/{payment.pk}/complete"),
        ("post", f"/kit/payments/payments/{payment.pk}/confirm"),
        ("get", f"/kit/payments/payments/{payment.pk}"),
    ):
        got = getattr(anonymous, method)(path, headers=HANBIT)
        assert got.status_code == 401, path
    viewer = login(member(shop.hanbit, "yu", "viewer"))
    assert (
        api(
            viewer, "/kit/payments/prepare", {"order_ref": "order:o1", "gateway": GATEWAY}, HANBIT
        ).status_code
        == 403
    )
    assert viewer.get(f"/kit/payments/payments/{payment.pk}", headers=HANBIT).status_code == 403
    assert PG.calls == []


def test_http_other_tenant_member_gets_404(shop: Shop) -> None:
    payment = shop.start("o1")
    outsider = login(member(shop.dasom, "park", "staff"))
    assert outsider.get(f"/kit/payments/payments/{payment.pk}", headers=DASOM).status_code == 404
    done = api(
        outsider,
        f"/kit/payments/payments/{payment.pk}/complete",
        {"orderId": payment.pk, "amount": 15000, "paymentKey": "k"},
        DASOM,
    )
    assert done.status_code == 404
    assert PG.calls == []


@pytest.mark.parametrize("body", [b"not json", b"[]", b"{}"])
def test_http_prepare_bad_body_is_400(shop: Shop, body: bytes) -> None:
    client = login(member(shop.hanbit, "kim", "staff"))
    got = client.post(
        "/kit/payments/prepare", data=body, content_type="application/json", headers=HANBIT
    )
    assert (got.status_code, got.json()["error"]) == (400, "invalid_args")


def test_http_complete_rejects_non_scalar_result(shop: Shop) -> None:
    payment = shop.start("o1")
    client = login(member(shop.hanbit, "kim", "staff"))
    got = api(client, f"/kit/payments/payments/{payment.pk}/complete", {"orderId": ["x"]}, HANBIT)
    assert got.status_code == 400


def test_http_confirm_manual_paid_by_fake_and_501_for_toss(shop: Shop) -> None:
    payment = shop.start("o1")
    client = login(member(shop.hanbit, "kim", "staff"))
    got = api(
        client, f"/kit/payments/payments/{payment.pk}/confirm", {"payment_token": "t"}, HANBIT
    )
    assert (got.status_code, got.json()["status"]) == (200, "paid")
    # 토스로 고정된 결제 — 수동 승인 능력이 없어 PG 를 부르기 전에 501
    with with_tenant(shop.hanbit):
        toss = Payment.objects.create(
            order_ref="order:o2",
            amount=30000,
            gateway="toss",
            adapter="toss",
            account_id="toss-test",
            created_at=datetime(2026, 3, 2, tzinfo=UTC),
        )
    calls = len(PG.calls)
    refused = api(
        client, f"/kit/payments/payments/{toss.pk}/confirm", {"payment_token": "t"}, HANBIT
    )
    assert (refused.status_code, refused.json()["error"]) == (501, "feature_unavailable")
    assert len(PG.calls) == calls


def test_http_methods_are_restricted(shop: Shop) -> None:
    client = login(member(shop.hanbit, "kim", "staff"))
    assert client.get("/kit/payments/prepare", headers=HANBIT).status_code == 405
    payment = shop.start("o1")
    assert client.post(f"/kit/payments/payments/{payment.pk}", headers=HANBIT).status_code == 405


# --- 웹훅 ---


def test_webhook_applies_pg_state_and_dedups_by_event_id(shop: Shop) -> None:
    payment = paid_in_pg(shop)
    endpoint, token = token_for("hanbit")
    body = hook_body(payment.pk, "evt-1")
    first = post_hook(token, body, signed(body))
    assert (first.status_code, first.json()["status"]) == (200, "ok")
    again = post_hook(token, body, signed(body))
    assert again.json()["status"] == "duplicate"
    fetches = [1 for op, _ in PG.calls if op == "fetch"]
    assert len(fetches) == 1
    with with_tenant(shop.hanbit):
        assert service.get_payment(shop.payer(), payment.pk).status == "paid"
    assert endpoint.pk in token


def test_webhook_without_event_id_refetches_each_time(shop: Shop) -> None:
    payment = paid_in_pg(shop)
    _, token = token_for("hanbit")
    body = hook_body(payment.pk)
    for _ in range(3):
        assert post_hook(token, body, signed(body)).status_code == 200
    assert len([1 for op, _ in PG.calls if op == "fetch"]) == 3
    assert PaymentEvent._base_manager.count() == 0  # check_tenancy: allow


def test_webhook_bad_token_or_gateway_is_404_without_calling_pg(shop: Shop) -> None:
    payment = paid_in_pg(shop)
    endpoint, token = token_for("hanbit")
    body = hook_body(payment.pk)
    secret = token.partition(".")[2]
    for path_token, gateway in (
        (f"{endpoint.pk}.{secret}x", GATEWAY),
        (f"{endpoint.pk}.", GATEWAY),
        (f"nope.{secret}", GATEWAY),
        ("nodot", GATEWAY),
        (token, "other"),
    ):
        got = post_hook(path_token, body, signed(body), gateway=gateway)
        assert (got.status_code, got.json()["error"]) == (404, "not_found"), path_token
    assert PG.calls == []
    assert endpoint.secret_hash != secret  # 비밀은 해시만 저장한다


def test_webhook_get_is_405(shop: Shop) -> None:
    _, token = token_for("hanbit")
    assert Client().get(f"/kit/payments/webhooks/{GATEWAY}/{token}/").status_code == 405


def test_webhook_signature_checked_and_recorded(shop: Shop) -> None:
    payment = paid_in_pg(shop)
    _, token = token_for("hanbit")
    body = hook_body(payment.pk, "evt-1")
    missing = post_hook(token, body)
    wrong = post_hook(token, body, signed(body, "other-secret"))
    tampered = post_hook(token, body + b" ", signed(body))
    for got in (missing, wrong, tampered):
        assert (got.status_code, got.json()["error"]) == (401, "invalid_signature")
        assert "signature" not in got.content.decode().replace("invalid_signature", "")
    assert PG.calls == []
    reasons = set(
        AuditEvent.objects.filter(action="payments.webhook").values_list(
            "meta__reason", flat=True
        )  # check_tenancy: allow
    )
    assert {"signature_missing", "signature_invalid"} <= reasons


def test_webhook_too_large_body_is_400(shop: Shop) -> None:
    _, token = token_for("hanbit")
    body = b"x" * (MAX_BODY + 1)
    got = post_hook(token, body, signed(body))
    assert (got.status_code, got.json()["error"]) == (400, "invalid_args")
    assert PG.calls == []


@override_settings(MIDDLEWARE=[], DATA_UPLOAD_MAX_MEMORY_SIZE=1)
def test_webhook_bad_token_is_404_before_the_body_is_read() -> None:
    """Django 본문 한도를 넘는 본문이어도 주소 거절이 먼저다(JSON 404, 400 HTML 이 아니다)."""
    got = post_hook("nope.secret", b"{}")
    assert (got.status_code, got.json()["error"]) == (404, "not_found")


def test_webhook_malformed_body_is_401(shop: Shop) -> None:
    _, token = token_for("hanbit")
    body = b"[1, 2]"
    got = post_hook(token, body, signed(body))
    assert got.status_code == 401


def test_webhook_unrelated_event_or_unknown_payment_is_ignored(shop: Shop) -> None:
    _, token = token_for("hanbit")
    other = hook_body("", kind="DEPOSIT_CALLBACK")
    assert post_hook(token, other, signed(other)).json()["status"] == "ignored"
    body = hook_body("01UNKNOWN0000000000000000A")
    got = post_hook(token, body, signed(body))
    assert got.json()["status"] == "unknown_payment"
    assert PG.calls == []


def test_webhook_cannot_touch_another_tenants_payment(shop: Shop) -> None:
    """다솜의 주소로 한빛 결제 id 를 보내도 붙지 않는다 — 문맥은 주소가 정한다."""
    payment = paid_in_pg(shop)  # 한빛
    _, dasom_token = token_for("dasom")
    body = hook_body(payment.pk, "evt-1")
    got = post_hook(dasom_token, body, signed(body))
    assert got.json()["status"] == "unknown_payment"
    assert PG.calls == []
    with with_tenant(shop.hanbit):
        assert service.get_payment(shop.payer(), payment.pk).status == "ready"


def test_webhook_pg_down_is_503_so_pg_retries(shop: Shop) -> None:
    payment = paid_in_pg(shop)
    _, token = token_for("hanbit")
    body = hook_body(payment.pk, "evt-1")
    PG.fail("fetch", "transient")
    down = post_hook(token, body, signed(body))
    assert down.status_code == 503
    retry = post_hook(token, body, signed(body))
    assert retry.json()["status"] == "ok"


def test_webhook_amount_mismatch_answers_200_and_flags(shop: Shop) -> None:
    payment = paid_in_pg(shop, amount=1)
    _, token = token_for("hanbit")
    body = hook_body(payment.pk, "evt-1")
    got = post_hook(token, body, signed(body))
    assert (got.status_code, got.json()["status"]) == (200, "mismatch")
    with with_tenant(shop.hanbit):
        stored = service.get_payment(shop.payer(), payment.pk)
    assert (stored.status, stored.mismatch) == ("ready", "amount")


# --- 관리 명령 ---


def test_command_webhook_prints_token_once_and_stores_hash(shop: Shop) -> None:
    out = StringIO()
    call_command("kit_payments", "webhook", GATEWAY, "--tenant", "hanbit", stdout=out)
    printed = out.getvalue()
    token = printed.rsplit("/", 2)[-2]
    endpoint = WebhookEndpoint.objects.get(pk=token.partition(".")[0])
    assert endpoint.tenant_id == shop.hanbit.pk
    assert token.partition(".")[2] not in endpoint.secret_hash
    assert service.find_endpoint(GATEWAY, token) is not None


def test_command_refetch_settles_pending_per_tenant(shop: Shop) -> None:
    payment = paid_in_pg(shop)
    Payment._base_manager.filter(pk=payment.pk).update(status="pending")  # check_tenancy: allow
    out = StringIO()
    call_command("kit_payments", "refetch", "--tenant", "dasom", stdout=out)
    assert "조회 0" in out.getvalue()
    call_command("kit_payments", "refetch", stdout=out)
    assert Payment._base_manager.get(pk=payment.pk).status == "paid"  # check_tenancy: allow


# --- 주기 작업 ---


def test_periodic_job_refetches_open_payments(shop: Shop) -> None:
    from sandcorp_kit.payments.jobs import refetch

    payment = paid_in_pg(shop)
    Payment._base_manager.filter(pk=payment.pk).update(status="pending")  # check_tenancy: allow
    run = JobContext("payments.refetch", shop.hanbit, datetime(2026, 3, 2, tzinfo=UTC), 1)
    with with_tenant(shop.hanbit):
        report = refetch(run)
    assert report == {"checked": 1, "changed": 1, "stuck": 0}
    assert Payment._base_manager.get(pk=payment.pk).status == "paid"  # check_tenancy: allow


def test_webhook_does_not_ask_for_a_csrf_token(shop: Shop) -> None:
    _, token = token_for("hanbit")
    body = hook_body("none", "evt-csrf")
    got = Client(enforce_csrf_checks=True).post(
        f"/kit/payments/webhooks/{GATEWAY}/{token}/", body, content_type="application/json"
    )
    assert (got.status_code, b"CSRF" in got.content) == (401, False)


def test_command_webhook_prints_the_address_of_the_chosen_mount(shop: Shop) -> None:
    def printed(**kit: object) -> str:
        out = StringIO()
        with override_settings(
            ROOT_URLCONF=MOUNTED_TWICE, SANDCORP_KIT={**settings.SANDCORP_KIT, **kit}
        ):
            call_command("kit_payments", "webhook", GATEWAY, "--tenant", "hanbit", stdout=out)
        return out.getvalue()

    with pytest.raises(CommandError, match="URL_NAMESPACE"):
        printed()
    assert f": /one/{GATEWAY}/" in printed(URL_NAMESPACE="pay-one")
    assert f": /o/two/{GATEWAY}/" in printed(URL_NAMESPACE="outer:pay-two")
