"""토스페이먼츠 어댑터(spec/modules/payments.md 「토스」, 명세 D4).

계정 옵션은 `SANDCORP_KIT["ADAPTERS"]["payments.gateway"]["toss"][<별칭>]["OPTIONS"]` =
`{"SECRET_KEY", "CLIENT_KEY", "MERCHANT_ID", "BASE_URL", "WEBHOOK_SECRET"}`. 인스턴스는 Slot
`payments.gateway` 경계만 만든다(시험은 `network=` 에 `FakeNetwork` 로 문서 예시 고정본을 건다 —
실계정·샌드박스 녹화는 L01).

호출은 관문(`core.outbound`) `configured` 전송기로만 한다. 비밀(Basic 인증)은 **정확한 경로**에만
실리는데(`Target` 은 접두어가 아니다) 토스 경로가 결제마다 다르므로 호출마다 그 경로로 전송기를
만든다. 효과 갈래: 요청 전 실패(`effect=none`)는 `Transient`, 쓰기 요청 뒤 응답을 잃으면(5xx·시간
초과) `Uncertain` — 재조회로 확정한다. 승인·취소는 응답을 믿지 않고 곧바로 재조회(`fetch`)해 그
결과를 돌려준다(포트원과 같다). 4xx 는 `GatewayRejected(pg_code)`, 인증 실패(401·403)와 관문
거부는 설정 오류.

웹훅: 토스 결제 상태 웹훅(`PAYMENT_STATUS_CHANGED`)에는 서명 머리가 없다. 주소의 비밀(`webhooks`)이
인증이고, 계정에 `WEBHOOK_SECRET` 이 있으면 `tosspayments-webhook-signature` 도 본다. 본문은 믿지
않고 `fetch` 재조회 결과만 반영한다.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from collections.abc import Mapping
from datetime import datetime
from typing import TYPE_CHECKING, ClassVar, cast

from sandcorp_kit.core.effects import guard_effect
from sandcorp_kit.core.errors import FeatureUnavailable, KitConfigError, Transient
from sandcorp_kit.core.ext import AccountRef, Adapter, Health, HealthStatus
from sandcorp_kit.core.outbound import (
    Header,
    Limits,
    Network,
    OutboundFailed,
    OutboundRefused,
    Reply,
    Target,
    Transmitter,
    configured,
    parse,
)
from sandcorp_kit.payments.errors import (
    GatewayRejected,
    PaymentMismatch,
    Uncertain,
    WebhookRejected,
)
from sandcorp_kit.payments.gateway import (
    PARTIAL_CANCEL,
    VIRTUAL_ACCOUNT,
    CheckoutParams,
    PgCancel,
    PgSnapshot,
    WebhookEvent,
    WebhookRequest,
)
from sandcorp_kit.payments.mask import mask_toss

if TYPE_CHECKING:
    from sandcorp_kit.payments.models import Payment

DEFAULT_BASE = "https://api.tosspayments.com"
SIGNATURE_HEADER = "tosspayments-webhook-signature"
TIME_HEADER = "tosspayments-webhook-transmission-time"
STATUS_CHANGED = "PAYMENT_STATUS_CHANGED"
# 결제 상태가 바뀌었다는 신호로 읽는 웹훅 종류 — 그 밖은 무시한다(200)
SIGNALS = frozenset({STATUS_CHANGED, "CANCEL_STATUS_CHANGED"})
PROBE_ORDER = "kit-health-probe"

# 토스 `status` → 키트 `Payment.Status`
STATUS = {
    "READY": "pending",
    "IN_PROGRESS": "pending",
    "WAITING_FOR_DEPOSIT": "waiting_deposit",
    "DONE": "paid",
    "PARTIAL_CANCELED": "partial_cancelled",
    "CANCELED": "cancelled",
    "ABORTED": "failed",
    "EXPIRED": "expired",
}

JSONObject = dict[str, object]


def _basic(secret_key: str) -> str:
    return "Basic " + base64.b64encode(f"{secret_key}:".encode()).decode()


def _when(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def snapshot(body: Mapping[str, object]) -> PgSnapshot:
    """토스 `Payment` 객체 → 정규화한 `PgSnapshot`(카드 번호·비밀은 `mask_toss` 가 버린다)."""
    provider = str(body.get("status", ""))
    status = STATUS.get(provider)
    if status is None:
        raise Uncertain("모르는 토스 결제 상태")
    receipt = body.get("receipt")
    cancels = body.get("cancels")
    done = [
        PgCancel(
            id=str(c.get("transactionKey", "")),
            amount=int(cast(int, c.get("cancelAmount", 0))),
            reason=str(c.get("cancelReason", "")),
            at=_when(c.get("canceledAt")),
        )
        for c in (cancels if isinstance(cancels, list) else [])
        if isinstance(c, Mapping) and c.get("cancelStatus", "DONE") == "DONE"
    ]
    return PgSnapshot(
        status=status,
        payment_id=str(body.get("orderId", "")),
        store_id=str(body.get("mId", "")),
        pg_tid=str(body.get("paymentKey", "")),
        amount=int(cast(int, body.get("totalAmount", 0))),
        currency=str(body.get("currency", "KRW")),
        method=str(body.get("method") or ""),
        paid_at=_when(body.get("approvedAt")),
        receipt_url=str(receipt.get("url", "")) if isinstance(receipt, Mapping) else "",
        cancels=tuple(done),
        raw=mask_toss(body),
        provider_status=provider,
    )


class TossGateway(Adapter):
    name: ClassVar[str] = "toss"
    fake: ClassVar[bool] = False
    capabilities: ClassVar[frozenset[str]] = frozenset({PARTIAL_CANCEL, VIRTUAL_ACCOUNT})
    required_options: ClassVar[frozenset[str]] = frozenset(
        {"SECRET_KEY", "CLIENT_KEY", "MERCHANT_ID"}
    )

    def __init__(
        self,
        options: Mapping[str, object],
        *,
        account: AccountRef,
        network: Network | None = None,
    ) -> None:
        super().__init__(options, account=account)
        self.network = network

    # --- 관문 ---

    def _base(self) -> str:
        return (self.option("BASE_URL") or DEFAULT_BASE).rstrip("/")

    def _transmitter(
        self, method: str, path: str, *, limits: Limits = Limits.API
    ) -> tuple[Transmitter, str]:
        """이 요청 하나(정확한 메서드·경로)에만 Basic 인증을 싣는 전송기와 URL."""
        url = parse(self._base() + path)
        target = Target(url.origin, method, url.path)
        sender = configured(
            "payments.toss",
            origins=[url.origin],
            limits=limits,
            credentials=[Header("Authorization", _basic(self.option("SECRET_KEY")), to=target)],
            network=self.network,
        )
        return sender, self._base() + path

    def _call(
        self,
        method: str,
        path: str,
        body: JSONObject | None = None,
        *,
        key: str = "",
        write: bool = False,
    ) -> Mapping[str, object]:
        """토스 호출 하나 — 2xx 본문을 돌려주고 나머지는 오류 갈래로 바꾼다."""
        guard_effect("결제 대행사 호출")
        data = None if body is None else json.dumps(body, ensure_ascii=False).encode()
        headers: dict[str, str] = {} if data is None else {"Content-Type": "application/json"}
        if key:
            headers["Idempotency-Key"] = key
        try:
            sender, url = self._transmitter(method, path)
            reply = sender.fetch(url, method=method, headers=headers, body=data)
        except OutboundRefused as error:
            raise KitConfigError(f"토스 호출을 관문이 거부했다: {error.reason}") from error
        except OutboundFailed as error:
            if error.effect == "none" or not write:
                raise Transient(f"연결 실패: {error.stage}/{error.reason}") from error
            raise Uncertain(f"응답 없음: {error.stage}/{error.reason}") from error
        return self._body(reply, write=write)

    def _body(self, reply: Reply, *, write: bool) -> Mapping[str, object]:
        status = reply.status
        if 200 <= status < 300:
            try:
                parsed = json.loads(reply.body)
            except ValueError as error:
                raise (Uncertain if write else Transient)("응답 본문을 읽지 못했다") from error
            if not isinstance(parsed, dict):
                raise (Uncertain if write else Transient)("응답 본문 모양이 틀렸다")
            return cast(Mapping[str, object], parsed)
        if status in (401, 403):
            raise KitConfigError("토스 인증 실패 — SECRET_KEY 를 확인한다")
        if status == 429:
            raise Transient("HTTP 429")
        if status >= 500:
            raise (Uncertain if write else Transient)(f"HTTP {status}")
        raise GatewayRejected(self._code(reply))

    @staticmethod
    def _code(reply: Reply) -> str:
        try:
            parsed = json.loads(reply.body)
            code = parsed.get("code") if isinstance(parsed, dict) else None
        except ValueError:
            code = None
        return str(code)[:100] if code else f"HTTP_{reply.status}"

    def health(self) -> Health:
        """없는 주문 조회 하나(읽기, 과금 없음). 404 면 인증이 통과한 것이라 `ok`, 401·403 이면 키
        오류로 `down`, 429 `degraded`."""
        path = f"/v1/payments/orders/{PROBE_ORDER}"
        try:
            sender, url = self._transmitter("GET", path, limits=Limits.HEALTH)
            answer = sender.fetch(url)
        except OutboundRefused as error:
            return Health(HealthStatus.DOWN, f"관문 거부: {error.reason}")
        except OutboundFailed as error:
            return Health(HealthStatus.DOWN, f"{error.stage}/{error.reason}")
        if answer.status in (200, 404):
            return Health(HealthStatus.OK, f"HTTP {answer.status}")
        if answer.status == 429:
            return Health(HealthStatus.DEGRADED, "HTTP 429")
        return Health(HealthStatus.DOWN, f"HTTP {answer.status}")

    # --- Gateway ---

    def prepare(self, payment: Payment) -> CheckoutParams:
        return CheckoutParams(
            payment_id=payment.pk,
            amount=payment.amount,
            currency=payment.currency,
            name=payment.name,
            store_id=self.option("MERCHANT_ID"),
            client_key=self.option("CLIENT_KEY"),
        )

    def complete(self, payment: Payment, client_result: Mapping[str, str]) -> PgSnapshot:
        """결제창이 돌려준 `paymentKey`·`orderId`·`amount` 를 서버 값과 맞춰 본 뒤 승인한다."""
        reasons = []
        if client_result.get("orderId") != payment.pk:
            reasons.append("payment_id")
        if client_result.get("amount") != str(payment.amount):
            reasons.append("amount")
        key = client_result.get("paymentKey", "")
        if not key:
            reasons.append("pg_tid")
        if reasons:
            raise PaymentMismatch(
                "클라이언트 결과가 결제와 맞지 않는다", extra={"reasons": ",".join(reasons)}
            )
        body: JSONObject = {"paymentKey": key, "orderId": payment.pk, "amount": payment.amount}
        self._call("POST", "/v1/payments/confirm", body, key=f"confirm-{payment.pk}", write=True)
        return self._after_write(payment)

    def confirm_manual(self, payment: Payment, payment_token: str) -> PgSnapshot:
        raise FeatureUnavailable("payments", "토스는 수동 승인을 쓰지 않는다")

    def cancel(
        self, payment: Payment, amount: int, reason: str, idempotency_key: str
    ) -> PgSnapshot:
        if not payment.pg_tid:
            raise GatewayRejected("NO_PG_TID", "PG 거래가 없는 결제는 취소할 수 없다")
        body: JSONObject = {"cancelReason": reason or "환불", "cancelAmount": amount}
        self._call(
            "POST",
            f"/v1/payments/{payment.pg_tid}/cancel",
            body,
            key=idempotency_key,
            write=True,
        )
        return self._after_write(payment)

    def _after_write(self, payment: Payment) -> PgSnapshot:
        """쓰기 응답을 믿지 않고 곧바로 재조회해 확정한다(명세 「시작 → 승인」 3). 쓰기는 닿았는데
        조회가 안 되면 `Uncertain` — 승인·취소는 이미 났을 수 있어 「요청이 나가지 않음」으로 돌리지
        않는다."""
        try:
            return self.fetch(payment)
        except Transient as error:
            raise Uncertain("쓰기는 닿았으나 결과 조회를 못 했다 — 재조회로 확정한다") from error

    def fetch(self, payment: Payment) -> PgSnapshot:
        return snapshot(self._call("GET", f"/v1/payments/orders/{payment.pk}"))

    def verify_webhook(self, request: WebhookRequest) -> WebhookEvent:
        secret = self.option("WEBHOOK_SECRET")
        if secret:
            self._check_signature(secret, request)
        try:
            body = json.loads(request.body)
        except ValueError:
            body = None
        if not isinstance(body, dict):
            raise WebhookRejected("malformed")
        kind = str(body.get("eventType", ""))
        data = body.get("data")
        if kind not in SIGNALS or not isinstance(data, dict):
            return WebhookEvent(kind=kind, payment_id="")
        event_id = body.get("eventId")
        return WebhookEvent(
            kind=kind,
            payment_id=str(data.get("orderId", "")),
            event_id=str(event_id) if isinstance(event_id, str) and event_id else None,
            pg_tid=str(data.get("paymentKey", "")),
        )

    @staticmethod
    def _check_signature(secret: str, request: WebhookRequest) -> None:
        header = request.headers.get(SIGNATURE_HEADER, "")
        sent = request.headers.get(TIME_HEADER, "")
        if not header or not sent:
            raise WebhookRejected("signature_missing")
        signed = request.body + b":" + sent.encode()
        expected = base64.b64encode(hmac.new(secret.encode(), signed, hashlib.sha256).digest())
        for part in header.split(","):
            version, _, value = part.strip().partition(":")
            if version == "v1" and hmac.compare_digest(value.encode(), expected):
                return
        raise WebhookRejected("signature_invalid")
