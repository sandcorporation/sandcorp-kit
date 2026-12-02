"""포트원 V2 어댑터(spec/modules/payments.md 「포트원」, 명세 M9).

계정 옵션은 `SANDCORP_KIT["ADAPTERS"]["payments.gateway"]["portone"][<별칭>]["OPTIONS"]` =
`{"API_SECRET", "STORE_ID", "CHANNEL_KEY", "WEBHOOK_SECRET", "BASE_URL"}`. 토스와 달리 포트원 V2 는
「승인 API」가 없다 — 결제창(SDK)이 결제를 끝내고, 서버는 `GET /payments/{paymentId}` 로 **조회해**
상점·결제 id·금액·상태를 검증한다(`complete` = 결제 결과 확인). 수동 승인 채널만 서버가 승인을 따로
부른다(`confirm_manual`, 능력 `manual_confirm`) — 그 응답도 믿지 않고 곧바로 조회로 확정한다.

호출은 관문(`core.outbound`) `configured` 전송기로만 한다. 인증 머리(`Authorization: PortOne
<API_SECRET>`)는 **정확한 메서드·경로**에만 실린다. 쓰기(승인·취소)에는 `Idempotency-Key`(RFC 8941
문자열 — 공식 V2 는 3시간 동안 같은 키의 재요청에 기존 응답을 돌려준다)를 싣는다. 효과 갈래는
토스와 같다: 요청 전 실패
(`effect=none`)는 `Transient`, 쓰기 요청 뒤 응답을 잃으면 `Uncertain`, 4xx 는
`GatewayRejected(pg_code)`, 401·403 과 관문 거부는 설정 오류. **취소는 응답을 받은 뒤 조회가
실패해도 `Uncertain`** 이다 — 취소 효과가 이미 났으므로 「요청이 나가지 않음(Transient)」으로
돌려 같은 환불을 다시 보내게 하면 안 된다. 취소 요청은 `currentCancellableAmount`(요청 시점의
취소 가능 잔액)도 실어 PG 가 한 번 더 막는다.

웹훅(Standard Webhooks): `webhook-id`(재전송에도 같은 안정 id)·`webhook-timestamp`·
`webhook-signature`(`v1,<base64 HMAC-SHA256(<id>.<timestamp>.<본문>)>`, 비밀은 `whsec_<base64>`).
서명이 없거나 틀리거나 시각이 5분을 벗어나면 거부한다. 본문은 믿지 않고 재조회 결과만 반영한다.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
from collections.abc import Mapping
from datetime import datetime
from typing import TYPE_CHECKING, ClassVar, cast
from urllib.parse import quote

from sandcorp_kit.core.clock import now
from sandcorp_kit.core.effects import guard_effect
from sandcorp_kit.core.errors import KitConfigError, Transient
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
    MANUAL_CONFIRM,
    PARTIAL_CANCEL,
    VIRTUAL_ACCOUNT,
    CheckoutParams,
    PgCancel,
    PgSnapshot,
    WebhookEvent,
    WebhookRequest,
)
from sandcorp_kit.payments.mask import mask_portone

if TYPE_CHECKING:
    from sandcorp_kit.payments.models import Payment

DEFAULT_BASE = "https://api.portone.io"
ID_HEADER = "webhook-id"
TIME_HEADER = "webhook-timestamp"
SIGNATURE_HEADER = "webhook-signature"
TOLERANCE_SECONDS = 300
PROBE_PAYMENT = "kit-health-probe"

# 서비스가 아는 PG 오류 코드(`service.NOT_FOUND`·`ALREADY_CANCELED`)로 옮기는 포트원 오류 type
CODES = {
    "PAYMENT_NOT_FOUND": "NOT_FOUND_PAYMENT",
    "PAYMENT_ALREADY_CANCELLED": "ALREADY_CANCELED_PAYMENT",
}

# 포트원 `status` → 키트 `Payment.Status`. 취소 진행 중(`CANCEL_PENDING`)은 아직 결과를 모른다 —
# 모르는 상태와 같이 `Uncertain` 으로 두고 재조회가 푼다.
STATUS = {
    "READY": "pending",
    "PAY_PENDING": "pending",
    "VIRTUAL_ACCOUNT_ISSUED": "waiting_deposit",
    "PAID": "paid",
    "PARTIAL_CANCELLED": "partial_cancelled",
    "CANCELLED": "cancelled",
    "FAILED": "failed",
}

METHOD = {
    "PaymentMethodCard": "card",
    "PaymentMethodEasyPay": "easy_pay",
    "PaymentMethodTransfer": "transfer",
    "PaymentMethodVirtualAccount": "virtual_account",
    "PaymentMethodMobile": "mobile",
}

JSONObject = dict[str, object]


def _when(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def _int(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def snapshot(body: Mapping[str, object]) -> PgSnapshot:
    """포트원 `Payment` 객체 → 정규화한 `PgSnapshot`(카드 번호·구매자·`pgResponse` 는 `mask_portone`
    이 버린다)."""
    provider = str(body.get("status", ""))
    status = STATUS.get(provider)
    if status is None:
        raise Uncertain("아직 확정되지 않았거나 모르는 포트원 결제 상태")
    amount = body.get("amount")
    total = _int(amount.get("total")) if isinstance(amount, Mapping) else 0
    method = body.get("method")
    kind = str(method.get("type", "")) if isinstance(method, Mapping) else ""
    cancels = body.get("cancels")
    done = [
        PgCancel(
            id=str(c.get("id", "")),
            amount=_int(c.get("totalAmount")),
            reason=str(c.get("reason", "")),
            at=_when(c.get("cancelledAt")),
        )
        for c in (cancels if isinstance(cancels, list) else [])
        if isinstance(c, Mapping) and c.get("status") == "SUCCEEDED"
    ]
    return PgSnapshot(
        status=status,
        payment_id=str(body.get("id", "")),
        store_id=str(body.get("storeId", "")),
        pg_tid=str(body.get("transactionId", "")),
        amount=total,
        currency=str(body.get("currency", "KRW")),
        method=METHOD.get(kind, ""),
        paid_at=_when(body.get("paidAt")),
        receipt_url=str(body.get("receiptUrl") or ""),
        cancels=tuple(done),
        raw=mask_portone(body),
        provider_status=provider,
    )


def _secret_bytes(secret: str) -> bytes:
    """`whsec_<base64>` → 키 바이트. 형식이 틀리면 설정 오류."""
    text = secret.removeprefix("whsec_")
    try:
        return base64.b64decode(text, validate=True)
    except (binascii.Error, ValueError) as error:
        raise KitConfigError("포트원 WEBHOOK_SECRET 형식이 틀리다(whsec_<base64>)") from error


def idem_header(*parts: str) -> str:
    """포트원 `Idempotency-Key` 값 — 같은 요청이면 같은 값(해시)이고, RFC 8941 문자열이라 쌍따옴표로
    감싼다. 공식은 16~256자 ASCII 를 받는다(환불 멱등 키는 짧거나 한글일 수 있어 그대로 쓰지
    않는다)."""
    digest = hashlib.sha256("\0".join(parts).encode()).hexdigest()
    return f'"kit-{digest}"'


def sign(secret: str, webhook_id: str, timestamp: str, body: bytes) -> str:
    """Standard Webhooks 서명 `v1,<base64>` — 시험·가짜 송신기가 같은 식을 쓴다."""
    signed = f"{webhook_id}.{timestamp}.".encode() + body
    digest = hmac.new(_secret_bytes(secret), signed, hashlib.sha256).digest()
    return "v1," + base64.b64encode(digest).decode()


class PortoneGateway(Adapter):
    name: ClassVar[str] = "portone"
    fake: ClassVar[bool] = False
    capabilities: ClassVar[frozenset[str]] = frozenset(
        {MANUAL_CONFIRM, PARTIAL_CANCEL, VIRTUAL_ACCOUNT}
    )
    required_options: ClassVar[frozenset[str]] = frozenset(
        {"API_SECRET", "STORE_ID", "CHANNEL_KEY", "WEBHOOK_SECRET"}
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
        """이 요청 하나(정확한 메서드·경로)에만 인증을 싣는 전송기와 URL."""
        url = parse(self._base() + path)
        target = Target(url.origin, method, url.path)
        sender = configured(
            "payments.portone",
            origins=[url.origin],
            limits=limits,
            credentials=[
                Header("Authorization", f"PortOne {self.option('API_SECRET')}", to=target)
            ],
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
        """포트원 호출 하나 — 2xx 본문을 돌려주고 나머지는 오류 갈래로 바꾼다. `key` 는
        `Idempotency-Key`(쓰기마다 — 응답을 잃고 같은 요청을 다시 보내도 PG 가 한 번만 처리한다)."""
        guard_effect("결제 대행사 호출")
        data = None if body is None else json.dumps(body, ensure_ascii=False).encode()
        headers: dict[str, str] = {} if data is None else {"Content-Type": "application/json"}
        if key:
            headers["Idempotency-Key"] = key
        try:
            sender, url = self._transmitter(method, path)
            reply = sender.fetch(url, method=method, headers=headers, body=data)
        except OutboundRefused as error:
            raise KitConfigError(f"포트원 호출을 관문이 거부했다: {error.reason}") from error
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
            raise KitConfigError("포트원 인증 실패 — API_SECRET 을 확인한다")
        if status == 429:
            raise Transient("HTTP 429")
        if status >= 500:
            raise (Uncertain if write else Transient)(f"HTTP {status}")
        raise GatewayRejected(self._code(reply))

    @staticmethod
    def _code(reply: Reply) -> str:
        try:
            parsed = json.loads(reply.body)
            kind = parsed.get("type") if isinstance(parsed, dict) else None
        except ValueError:
            kind = None
        if not kind:
            return f"HTTP_{reply.status}"
        return CODES.get(str(kind), str(kind)[:100])

    def health(self) -> Health:
        """없는 결제 조회 하나(읽기, 과금 없음). 404 면 인증이 통과한 것이라 `ok`, 401·403 이면 키
        오류로 `down`, 429 `degraded`."""
        path = self._lookup(PROBE_PAYMENT)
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

    def _lookup(self, payment_id: str) -> str:
        store = quote(self.option("STORE_ID"), safe="")
        return f"/payments/{quote(payment_id, safe='')}?storeId={store}"

    # --- Gateway ---

    def prepare(self, payment: Payment) -> CheckoutParams:
        return CheckoutParams(
            payment_id=payment.pk,
            amount=payment.amount,
            currency=payment.currency,
            name=payment.name,
            store_id=self.option("STORE_ID"),
            client_key=self.option("CHANNEL_KEY"),
        )

    def fetch(self, payment: Payment) -> PgSnapshot:
        return snapshot(self._call("GET", self._lookup(payment.pk)))

    def complete(self, payment: Payment, client_result: Mapping[str, str]) -> PgSnapshot:
        """결제창이 돌려준 `paymentId`(·`txId`)를 서버 값과 맞춰 본 뒤 **조회**한다. 상점·금액·통화·
        상태 검증은 `service` 의 결속 비교가 한다."""
        reasons = []
        if client_result.get("paymentId") != payment.pk:
            reasons.append("payment_id")
        if reasons:
            raise PaymentMismatch(
                "클라이언트 결과가 결제와 맞지 않는다", extra={"reasons": ",".join(reasons)}
            )
        snap = self.fetch(payment)
        sent = client_result.get("txId", "")
        if sent and snap.pg_tid and sent != snap.pg_tid:
            raise PaymentMismatch(
                "클라이언트가 말한 거래가 PG 의 거래와 다르다", extra={"reasons": "pg_tid"}
            )
        return snap

    def confirm_manual(self, payment: Payment, payment_token: str) -> PgSnapshot:
        """수동 승인 채널의 승인 — 결제 토큰으로 승인하고 응답을 믿지 않고 곧바로 조회한다."""
        if not payment_token:
            raise PaymentMismatch("결제 토큰이 없다", extra={"reasons": "payment_token"})
        body: JSONObject = {
            "storeId": self.option("STORE_ID"),
            "paymentToken": payment_token,
        }
        if payment.pg_tid:
            body["txId"] = payment.pg_tid
        key = idem_header("confirm", payment.pk, payment_token)
        self._call(
            "POST", f"/payments/{quote(payment.pk, safe='')}/confirm", body, key=key, write=True
        )
        return self._after_write(payment)

    def cancel(
        self, payment: Payment, amount: int, reason: str, idempotency_key: str
    ) -> PgSnapshot:
        """취소. `Idempotency-Key`(환불의 멱등 키에서 만든 값)로 같은 환불의 재전송을 PG 가 한 번만
        처리하게 하고(공식 V2: 같은 키는 3시간 동안 기존 응답을 돌려준다), 요청 시점의 취소 가능
        잔액도
        실어 한 번 더 막는다. 응답을 받은 뒤의 조회 실패는 `Uncertain`(취소는 이미 났을 수
        있다)이다."""
        body: JSONObject = {
            "storeId": self.option("STORE_ID"),
            "reason": reason or "환불",
            "amount": amount,
            "currentCancellableAmount": payment.amount - payment.cancelled_amount,
        }
        key = idem_header("cancel", payment.pk, idempotency_key)
        self._call(
            "POST", f"/payments/{quote(payment.pk, safe='')}/cancel", body, key=key, write=True
        )
        return self._after_write(payment)

    def _after_write(self, payment: Payment) -> PgSnapshot:
        try:
            return self.fetch(payment)
        except Transient as error:
            raise Uncertain("쓰기는 닿았으나 결과 조회를 못 했다 — 재조회로 확정한다") from error

    def verify_webhook(self, request: WebhookRequest) -> WebhookEvent:
        headers = request.headers
        webhook_id = headers.get(ID_HEADER, "")
        stamp = headers.get(TIME_HEADER, "")
        given = headers.get(SIGNATURE_HEADER, "")
        if not (webhook_id and stamp and given):
            raise WebhookRejected("signature_missing")
        try:
            sent_at = int(stamp)
        except ValueError:
            raise WebhookRejected("timestamp_invalid") from None
        if abs(int(now().timestamp()) - sent_at) > TOLERANCE_SECONDS:
            raise WebhookRejected("timestamp_stale")
        expected = sign(self.option("WEBHOOK_SECRET"), webhook_id, stamp, request.body)
        if not any(hmac.compare_digest(part.encode(), expected.encode()) for part in given.split()):
            raise WebhookRejected("signature_invalid")
        try:
            body = json.loads(request.body)
        except ValueError:
            body = None
        if not isinstance(body, dict):
            raise WebhookRejected("malformed")
        kind = str(body.get("type", ""))
        data = body.get("data")
        if not kind.startswith("Transaction.") or not isinstance(data, dict):
            return WebhookEvent(kind=kind, payment_id="")
        # 다른 상점의 알림은 우리 것이 아니다 — 서명이 맞아도 무시한다
        store = data.get("storeId")
        if isinstance(store, str) and store and store != self.option("STORE_ID"):
            return WebhookEvent(kind=kind, payment_id="")
        return WebhookEvent(
            kind=kind,
            payment_id=str(data.get("paymentId", "")),
            event_id=webhook_id,
            pg_tid=str(data.get("transactionId", "")),
        )
