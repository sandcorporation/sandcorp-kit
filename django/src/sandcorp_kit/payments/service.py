"""결제 서비스(spec/modules/payments.md 「흐름」·「안전」).

입구(HTTP `payments.http`·웹훅 `payments.webhooks`·주기 작업·관리 명령·데모)는 모두 이 함수들을
부른다 — 금액 재계산·결속 검사·`version` 조건부 저장·환불 예약이 여기 한 자리에 있다.

저장은 다섯 길(웹훅·`complete`·`confirm_manual`·환불 응답·주기 재조회)이 모두 `_settle` 하나로
간다. PG 가 진실이므로 읽은 판(`version`)이 아직 같을 때만 쓰고(`UPDATE … WHERE version=?`), 0행이면
PG 를 다시 조회해 되풀이한다(최대 `MAX_TRIES`). 그래도 못 쓰면 주기 재조회가 이어받는다.
"""

from __future__ import annotations

import contextlib
import hashlib
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta

from django.db import IntegrityError, transaction
from django.db.models import Count, Q, Sum

from sandcorp_kit.core import ids
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.conf import tenancy
from sandcorp_kit.core.context import current_tenant
from sandcorp_kit.core.errors import (
    FeatureUnavailable,
    NotFound,
    Transient,
)
from sandcorp_kit.core.events import declare_event, emit
from sandcorp_kit.core.ext.adapter import AccountRef
from sandcorp_kit.core.ext.bindings import Pending, RecordSource, Unassigned
from sandcorp_kit.core.fields import pii_policy
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.core.scoped import get_scoped, scoped_update
from sandcorp_kit.core.transitions import DONE, FAILED, OPEN, Edge, StateMachine
from sandcorp_kit.payments import slots, trail
from sandcorp_kit.payments.errors import (
    GatewayRejected,
    OrderNotPayable,
    PaymentMismatch,
    RefundNotAllowed,
    Uncertain,
)
from sandcorp_kit.payments.gateway import (
    PARTIAL_CANCEL,
    CheckoutParams,
    Gateway,
    PgSnapshot,
)
from sandcorp_kit.payments.models import Payment, PaymentEvent, Refund, WebhookEndpoint
from sandcorp_kit.payments.orders import resolve_order
from sandcorp_kit.payments.policy import check_refund
from sandcorp_kit.perm.check import require

ops = logging.getLogger("sandcorp_kit.ops")
log = logging.getLogger(__name__)

PAYMENT_PAID = declare_event("payments.payment.paid")
PAYMENT_CANCELLED = declare_event("payments.payment.cancelled")
REFUND_COMPLETED = declare_event("payments.refund.completed")

SCOPE_PAY = "payments.pay"
SCOPE_READ = "payments.read"
SCOPE_REFUND = "payments.refund"

MAX_TRIES = 3
ALREADY_PROCESSED = "ALREADY_PROCESSED_PAYMENT"
ALREADY_CANCELED = "ALREADY_CANCELED_PAYMENT"
NOT_FOUND = "NOT_FOUND_PAYMENT"
# 이 시간이 지나도 확정되지 못한 결제·환불은 운영 알림(주기 재조회)
STUCK_AFTER = timedelta(hours=24)
# 예약만 된 환불(`reserved`)이 이 시간을 넘으면 주기 작업이 다시 보낸다 — 요청 전 실패로
# 되돌아왔거나
# 예약 직후 프로세스가 멈춘 환불이다(이보다 어린 것은 호출한 쪽이 지금 보내는 중일 수 있다)
RESERVED_GRACE = timedelta(minutes=2)

_P = Payment.Status
_R = Refund.Status

PAYMENTS = StateMachine(
    Payment,
    kinds={
        _P.READY: OPEN,
        _P.PENDING: OPEN,
        _P.WAITING_DEPOSIT: OPEN,
        _P.PAID: OPEN,
        _P.PARTIAL_CANCELLED: OPEN,
        _P.UNKNOWN: OPEN,  # 재조회로 스스로 풀린다
        _P.CANCELLED: DONE,
        _P.FAILED: FAILED,
        _P.EXPIRED: FAILED,
    },
    initial={_P.READY},
    edges={
        "to_pending": Edge({_P.READY, _P.UNKNOWN, _P.PENDING}, _P.PENDING),
        "to_waiting_deposit": Edge(
            {_P.READY, _P.PENDING, _P.UNKNOWN, _P.WAITING_DEPOSIT}, _P.WAITING_DEPOSIT
        ),
        "to_paid": Edge({_P.READY, _P.PENDING, _P.WAITING_DEPOSIT, _P.UNKNOWN}, _P.PAID),
        "to_partial_cancelled": Edge(
            {_P.PAID, _P.PARTIAL_CANCELLED, _P.UNKNOWN}, _P.PARTIAL_CANCELLED
        ),
        "to_cancelled": Edge(
            {
                _P.READY,
                _P.PENDING,
                _P.WAITING_DEPOSIT,
                _P.PAID,
                _P.PARTIAL_CANCELLED,
                _P.UNKNOWN,
            },
            _P.CANCELLED,
        ),
        "to_failed": Edge({_P.READY, _P.PENDING, _P.WAITING_DEPOSIT, _P.UNKNOWN}, _P.FAILED),
        "to_expired": Edge({_P.READY, _P.PENDING, _P.WAITING_DEPOSIT, _P.UNKNOWN}, _P.EXPIRED),
        "to_unknown": Edge({_P.READY, _P.PENDING, _P.WAITING_DEPOSIT}, _P.UNKNOWN),
        # 승인 요청이 PG 에 닿지 않았다(재조회가 「기록 없음」) — 다시 시작할 수 있다
        "to_ready": Edge({_P.UNKNOWN}, _P.READY),
    },
)

REFUNDS = StateMachine(
    Refund,
    kinds={
        _R.RESERVED: OPEN,
        _R.REQUESTED: OPEN,
        _R.UNKNOWN: OPEN,
        _R.COMPLETED: DONE,
        _R.FAILED: FAILED,
    },
    initial={_R.RESERVED},
    edges={
        "request": Edge({_R.RESERVED}, _R.REQUESTED),
        "unsent": Edge({_R.REQUESTED}, _R.RESERVED),
        "to_unknown": Edge({_R.REQUESTED}, _R.UNKNOWN),
        "complete": Edge({_R.RESERVED, _R.REQUESTED, _R.UNKNOWN}, _R.COMPLETED),
        "fail": Edge({_R.REQUESTED, _R.UNKNOWN}, _R.FAILED),
    },
)

# PG 상태(정규화된 값) → 간선
_EDGE: Mapping[str, str] = {
    _P.PENDING: "to_pending",
    _P.WAITING_DEPOSIT: "to_waiting_deposit",
    _P.PAID: "to_paid",
    _P.PARTIAL_CANCELLED: "to_partial_cancelled",
    _P.CANCELLED: "to_cancelled",
    _P.FAILED: "to_failed",
    _P.EXPIRED: "to_expired",
}
# 아직 확정되지 않은 결제 — 주기 재조회·`kit_check` 의 「미확정」
UNSETTLED = (_P.PENDING, _P.WAITING_DEPOSIT, _P.UNKNOWN)
# 환불 가능액에서 빼는 환불(성공했거나 아직 모르는 것 — 실패만 풀어 준다)
HOLDING = (_R.RESERVED, _R.REQUESTED, _R.UNKNOWN, _R.COMPLETED)


# --- 어댑터 해석 ---


def _gateway(payment: Payment) -> Gateway:
    """기록이 고정한 (어댑터, 계정)의 어댑터 — 지금 바인딩이 아니다(M0.1 「기록 해석」)."""
    return slots.gateway.resolve_recorded(
        payment.gateway,
        tenant=current_tenant() if tenancy() == "multi" else None,
        adapter=payment.adapter,
        account_id=payment.account_id,
    )


def _supports(payment: Payment, capability: str) -> bool:
    return slots.gateway.supports(capability, payment.gateway, recorded=payment)


# --- 읽기 ---


def get_payment(principal: Principal, payment_id: str, *, scope: str = SCOPE_READ) -> Payment:
    """문맥 테넌트의 결제. 다른 테넌트 id 는 없는 것과 같다."""
    payment = Payment.objects.filter(pk=payment_id).first()
    if payment is None:
        raise NotFound("결제가 없다")
    require(principal, scope, payment)
    policy = pii_policy()
    if (
        policy is not None
    ):  # 법정 보관 중인 결제(정보주체 파기 뒤)는 `privacy.reveal` 이 있어야 읽는다
        policy.check_held(principal, payment)
    return payment


def _fresh(payment: Payment) -> Payment:
    return get_scoped(Payment, payment.pk)


# --- 시작 ---


@dataclass(frozen=True, slots=True)
class Checkout:
    payment: Payment
    params: CheckoutParams


def prepare(principal: Principal, order_ref: str, *, gateway: str) -> Checkout:
    """주문의 결제를 시작한다 — 금액은 서버가 주문에서 다시 계산하고 결제 행(`ready`)을 만든다.

    같은 주문의 열린 결제(`ready`)가 같은 금액이면 다시 쓴다. 금액·PG 가 달라졌으면 **PG 에 이미
    결제가 있는지 먼저 조회**한다(결제창에서 결제하고 웹훅·`complete` 가 오기 전에 만료시키면 과금된
    결제를 버린다). 기록이 없을 때만 만료시키고 새로 만든다. 진행 중·결제됨이면
    `OrderNotPayable`(409), PG 를 조회하지 못하면 `Transient`(만료하지 않는다)."""
    require(principal, SCOPE_PAY)
    order = resolve_order(principal, order_ref)
    latest = Payment.objects.filter(order_ref=order_ref).order_by("-attempt").first()
    attempt = 1
    if latest is not None:
        attempt = latest.attempt + 1
        if latest.status == _P.READY:
            if (latest.amount, latest.currency, latest.gateway) == (
                order.amount,
                order.currency,
                gateway,
            ):
                return Checkout(latest, _gateway(latest).prepare(latest))
            latest = _settle_before_expire(latest)
        if latest.status == _P.READY:
            _expire(latest)
        elif latest.status not in (_P.CANCELLED, _P.FAILED, _P.EXPIRED):
            raise OrderNotPayable(
                "이 주문은 지금 결제를 시작할 수 없다", extra={"status": latest.status}
            )
    ref = slots.gateway.pin(gateway)
    payment = Payment(
        order_ref=order_ref,
        attempt=attempt,
        name=order.name[:100],
        amount=order.amount,
        currency=order.currency,
        gateway=gateway,
        adapter=ref.adapter,
        account_id=ref.id,
        created_at=now(),
    )
    PAYMENTS.check_initial(_P.READY, payment)
    params = _gateway(payment).prepare(payment)
    payment.store_id = params.store_id
    try:
        with transaction.atomic():
            payment.save(force_insert=True)
            _audit_payment(payment, ("", 0), by=principal)
    except IntegrityError:
        # 같은 주문의 동시 시작 — 먼저 만든 쪽이 이긴다
        raise OrderNotPayable("이 주문은 지금 결제를 시작할 수 없다") from None
    return Checkout(payment, params)


def _settle_before_expire(payment: Payment) -> Payment:
    """`ready` 결제를 만료시키기 전 PG 가 말하는 상태를 저장한다 — PG 에 기록이 없으면(결제창을
    열지 않았다) 그대로 돌려준다. 조회 실패(`Transient`·`Uncertain`)는 올린다 — 확인 못 하면
    만료시키지 않는다."""
    try:
        snap = _gateway(payment).fetch(payment)
    except GatewayRejected as error:
        if error.pg_code != NOT_FOUND:
            raise
        return payment
    return _settle(payment, snap)


def _audit_payment(
    payment: Payment, before: tuple[str, int], *, by: Principal | None = None
) -> None:
    """결제 상태 변화 한 건의 업무 감사 — 전이와 같은 트랜잭션에서 부른다. PG 거래 id 는 넣지
    않는다."""
    trail.record(
        f"payments.payment.{payment.status}",
        target_type="payment",
        target_id=payment.pk,
        changes={
            "status": (before[0], payment.status),
            "cancelled_amount": (before[1], payment.cancelled_amount),
        },
        meta={
            "order_ref": payment.order_ref,
            "attempt": payment.attempt,
            "gateway": payment.gateway,
            "amount": payment.amount,
            **(trail.by(by) if by is not None else {}),
        },
    )


def _expire(payment: Payment) -> None:
    before = (payment.status, payment.cancelled_amount)
    with transaction.atomic():
        changed = PAYMENTS.transition(
            Payment.objects,
            payment.pk,
            "to_expired",
            guard=Q(version=payment.version),
            version=payment.version + 1,
            last_event_at=now(),
        )
        if changed:
            PAYMENTS.mirror(payment, "to_expired", version=payment.version + 1)
            _audit_payment(payment, before)
    if not changed:  # 그 사이 다른 쪽이 이 결제를 움직였다 — 새 시도를 만들지 않는다
        raise OrderNotPayable("이 주문은 지금 결제를 시작할 수 없다")


# --- 결속 검사 ---


def _compare(payment: Payment, snap: PgSnapshot) -> list[str]:
    """어긋난 칸 이름(값은 담지 않는다) — 상점·결제 id·금액·통화·PG 거래·취소 합계."""
    found: list[str] = []
    if snap.payment_id != payment.pk:
        found.append("payment_id")
    if payment.store_id and snap.store_id and snap.store_id != payment.store_id:
        found.append("store_id")
    if snap.amount != payment.amount:
        found.append("amount")
    if snap.currency != payment.currency:
        found.append("currency")
    if payment.pg_tid and snap.pg_tid and snap.pg_tid != payment.pg_tid:
        found.append("pg_tid")
    if snap.cancelled > payment.amount:
        found.append("cancelled")
    return found


def _flag_mismatch(payment: Payment, reasons: list[str]) -> PaymentMismatch:
    """`mismatch` 표시·보안 기록·운영 알림. 상태는 바꾸지 않는다(PG 값으로 덮지 않는다)."""
    text = ",".join(sorted(reasons))
    scoped_update(Payment.objects.filter(pk=payment.pk), mismatch=text[:100])
    payment.mismatch = text[:100]
    try:
        from sandcorp_kit.audit.security import record_security
    except ImportError:
        pass
    else:
        record_security(
            "payments.mismatch",
            text,
            meta={"payment": payment.pk, "order": payment.order_ref},
            tenant_id=str(payment.tenant_id),
        )
    ops.error("결제 %s: 결속 불일치(%s) — 확인 필요", payment.pk, text)
    return PaymentMismatch("PG 응답이 결제와 맞지 않는다", extra={"reasons": text})


# --- 저장 — 다섯 길이 모두 여기를 지난다 ---


def _apply(payment: Payment, snap: PgSnapshot) -> Payment | None:
    """읽은 판(`payment.version`)에 대한 조건부 저장 한 번. 판이 바뀌었으면 None(재조회 필요).

    같은 상태·금액·취소 합계면 쓰지 않는다(판 번호도 사건도 늘지 않는다 — 멱등)."""
    reasons = _compare(payment, snap)
    if reasons:
        raise _flag_mismatch(payment, reasons)
    unchanged = (
        snap.status == payment.status
        and snap.cancelled == payment.cancelled_amount
        and (not snap.pg_tid or snap.pg_tid == payment.pg_tid)
    )
    if unchanged:
        return payment
    edge = _EDGE.get(snap.status)
    if edge is None or not PAYMENTS.can(payment.status, edge):
        raise _flag_mismatch(payment, ["regressed"])
    at = now()
    fields: dict[str, object] = {
        "version": payment.version + 1,
        "cancelled_amount": snap.cancelled,
        "last_event_at": at,
        "raw": dict(snap.raw),
        "pg_tid": snap.pg_tid or payment.pg_tid,
        "method": snap.method or payment.method,
        "receipt_url": snap.receipt_url or payment.receipt_url,
        "paid_at": snap.paid_at or payment.paid_at,
        "store_id": snap.store_id or payment.store_id,
    }
    before = (payment.status, payment.cancelled_amount)
    with transaction.atomic():
        changed = PAYMENTS.transition(
            Payment.objects, payment.pk, edge, guard=Q(version=payment.version), **fields
        )
        if not changed:
            return None
        PAYMENTS.mirror(payment, edge, **fields)
        _audit_payment(payment, before)
        _emit_state(payment)
    return payment


def _emit_state(payment: Payment) -> None:
    """상태 사건은 (결제, 새 상태, 새 판)마다 하나 — `event_id` 가 같으면 한 번만 배달된다."""
    name = {"paid": PAYMENT_PAID, "cancelled": PAYMENT_CANCELLED}.get(payment.status)
    if name is None:
        return
    emit(
        name,
        payload={
            "payment": payment.pk,
            "order_ref": payment.order_ref,
            "amount": payment.amount,
            "currency": payment.currency,
            "cancelled_amount": payment.cancelled_amount,
        },
        aggregate=payment,
        event_id=f"{payment.pk}:{payment.status}:{payment.version}",
    )


def _fetch(payment: Payment) -> PgSnapshot | None:
    """PG 재조회. PG 에 기록이 없으면(`NOT_FOUND_PAYMENT`) None — `unknown` 은 요청이 닿지
    않은 것이라 `ready` 로 돌린다. 조회 실패(`Transient`·`Uncertain`)는 그대로 올린다."""
    try:
        return _gateway(payment).fetch(payment)
    except GatewayRejected as error:
        if error.pg_code != NOT_FOUND:
            raise
        before = (payment.status, payment.cancelled_amount)
        with transaction.atomic():
            changed = PAYMENTS.transition(
                Payment.objects,
                payment.pk,
                "to_ready",
                guard=Q(version=payment.version),
                version=payment.version + 1,
                last_event_at=now(),
            )
            if changed:  # 판이 바뀌었으면 다른 쪽이 움직인 것 — 호출한 쪽이 다시 읽는다
                PAYMENTS.mirror(payment, "to_ready", version=payment.version + 1)
                _audit_payment(payment, before)
        return None


def _settle(payment: Payment, snap: PgSnapshot) -> Payment:
    """`snap` 을 읽은 판 기준으로 저장한다. 판이 바뀌었으면 PG 를 다시 조회해 되풀이(최대
    `MAX_TRIES`). 끝내 못 쓰면 그대로 돌려준다 — 주기 재조회가 이어받는다."""
    current = payment
    for attempt in range(MAX_TRIES):
        if attempt:
            current = _fresh(current)
            found = _fetch(current)
            if found is None:
                return _fresh(current)
            snap = found
        done = _apply(current, snap)
        if done is not None:
            return done
    ops.warning("결제 %s: 저장이 %d번 겹쳐 주기 재조회로 넘긴다", payment.pk, MAX_TRIES)
    return _fresh(payment)


def _mark_unknown(payment: Payment) -> None:
    before = (payment.status, payment.cancelled_amount)
    with transaction.atomic():
        changed = PAYMENTS.transition(
            Payment.objects,
            payment.pk,
            "to_unknown",
            guard=Q(version=payment.version),
            version=payment.version + 1,
            last_event_at=now(),
        )
        if changed:
            PAYMENTS.mirror(payment, "to_unknown", version=payment.version + 1)
            _audit_payment(payment, before)


def _reconcile(payment: Payment) -> Payment:
    """PG 를 다시 조회해 저장한다. 조회가 안 되면(일시 오류) 그대로 둔다."""
    current = _fresh(payment)
    try:
        snap = _fetch(current)
    except (Transient, Uncertain):
        return current
    # PG 에 기록이 없으면(`_fetch` 가 `ready` 로 돌렸다) 돌린 뒤의 행을 돌려준다
    return _fresh(current) if snap is None else _settle(current, snap)


# --- 결제 완료 ---


def complete(principal: Principal, payment_id: str, client_result: Mapping[str, str]) -> Payment:
    """클라이언트가 결제창에서 받은 결과로 결제를 확정한다(서버가 PG 에 승인 요청).

    이미 결제된 건은 PG 를 부르지 않고 그대로(멱등). 응답을 모르면(`Uncertain`) `unknown` 으로
    두고 재조회로 확정하며, 재조회도 안 되면 `Uncertain`(500)을 올린다."""
    payment = get_payment(principal, payment_id, scope=SCOPE_PAY)
    if payment.status not in (_P.READY, _P.PENDING, _P.WAITING_DEPOSIT, _P.UNKNOWN):
        return payment
    gateway = _gateway(payment)
    try:
        snap = gateway.complete(payment, client_result)
    except PaymentMismatch as error:
        reasons = error.extra.get("reasons", "client").split(",")
        raise _flag_mismatch(payment, reasons) from error
    except Uncertain:
        return _after_uncertain(payment)
    except GatewayRejected as error:
        if error.pg_code == ALREADY_PROCESSED:
            return _reconcile(payment)
        _reject(payment, error)
        raise
    return _settle(payment, snap)


def _after_uncertain(payment: Payment) -> Payment:
    _mark_unknown(payment)
    result = _reconcile(payment)
    if result.status == _P.UNKNOWN:
        raise Uncertain("결제 결과를 아직 모른다 — 재조회로 확정한다")
    return result


def _reject(payment: Payment, error: GatewayRejected) -> None:
    """PG 가 승인을 확정적으로 거절했다 — 결제는 실패(같은 주문은 새 시도로 다시 시작한다)."""
    before = (payment.status, payment.cancelled_amount)
    with transaction.atomic():
        changed = PAYMENTS.transition(
            Payment.objects,
            payment.pk,
            "to_failed",
            guard=Q(version=payment.version),
            version=payment.version + 1,
            last_event_at=now(),
        )
        if changed:
            PAYMENTS.mirror(payment, "to_failed", version=payment.version + 1)
            _audit_payment(payment, before)
    log.info("결제 %s: PG 거절(%s)", payment.pk, error.pg_code)


def confirm_manual(principal: Principal, payment_id: str, payment_token: str) -> Payment:
    """결제 토큰을 받아 서버가 승인하는 PG 용(수동 승인 능력). 능력이 없는 PG 는 501."""
    payment = get_payment(principal, payment_id, scope=SCOPE_PAY)
    if not _supports(payment, "manual_confirm"):
        raise FeatureUnavailable("payments", "이 결제 대행사는 수동 승인을 쓰지 않는다")
    if payment.status not in (_P.READY, _P.PENDING, _P.WAITING_DEPOSIT, _P.UNKNOWN):
        return payment
    try:
        snap = _gateway(payment).confirm_manual(payment, payment_token)
    except Uncertain:
        return _after_uncertain(payment)
    return _settle(payment, snap)


def refetch(payment: Payment) -> Payment:
    """주기 재조회·관리 명령 — PG 가 말하는 상태를 저장한다. 불일치는 `PaymentMismatch`."""
    snap = _fetch(payment)
    return _fresh(payment) if snap is None else _settle(payment, snap)


# --- 웹훅 ---


def create_webhook_endpoint(gateway: str) -> tuple[WebhookEndpoint, str]:
    """문맥 테넌트의 웹훅 주소 하나(관리 명령·셸 입구) — 돌려주는 토큰(`<id>.<비밀>`)은 **이때
    한 번만** 보인다(해시만 저장)."""
    ref = slots.gateway.pin(gateway)
    secret = ids.token_urlsafe(32)
    endpoint = WebhookEndpoint(
        tenant=current_tenant(),
        gateway=gateway,
        adapter=ref.adapter,
        account_id=ref.id,
        secret_hash=hashlib.sha256(secret.encode()).hexdigest(),
        created_at=now(),
    )
    endpoint.save(force_insert=True)
    return endpoint, f"{endpoint.pk}.{secret}"


def find_endpoint(gateway: str, token: str) -> WebhookEndpoint | None:
    """주소 토큰 → 엔드포인트(상수 시간 비교). 틀리면 None."""
    import hmac

    endpoint_id, _, secret = token.partition(".")
    if not endpoint_id or not secret:
        return None
    endpoint = (
        WebhookEndpoint.objects.filter(pk=endpoint_id, gateway=gateway)
        .select_related("tenant")
        .first()
    )
    if endpoint is None:
        return None
    given = hashlib.sha256(secret.encode()).hexdigest()
    if not hmac.compare_digest(given, endpoint.secret_hash):
        return None
    return endpoint


@dataclass(frozen=True, slots=True)
class WebhookOutcome:
    """웹훅 처리 결과 — `applied` 는 이 요청이 상태를 새로 썼는가."""

    status: str  # ok | duplicate | unknown_payment
    payment: Payment | None = None
    applied: bool = False


def receive_webhook(
    endpoint: WebhookEndpoint, event_payment_id: str, event_id: str | None
) -> WebhookOutcome:
    """검증된 웹훅이 가리키는 결제를 **재조회**해 저장한다(문맥 테넌트 안에서 부른다).

    범위는 (테넌트, 어댑터, 계정 ID, 결제 id) — 다른 계정·다른 테넌트 결제에 붙지 않는다. 안정
    이벤트 id 가 있으면 같은 id 의 재전송은 재조회 없이 버린다(저장 성공 뒤에만 기록). 없으면 매번
    재조회하고 저장은 멱등이다. 조회 실패는 `Transient`(503) — PG 가 다시 보낸다."""
    payment = Payment.objects.filter(
        pk=event_payment_id, adapter=endpoint.adapter, account_id=endpoint.account_id
    ).first()
    if payment is None:
        return WebhookOutcome("unknown_payment")
    if (
        event_id
        and PaymentEvent.objects.filter(
            adapter=endpoint.adapter, account_id=endpoint.account_id, event_id=event_id
        ).exists()
    ):
        return WebhookOutcome("duplicate", payment)
    before = payment.version
    # 조회 실패(Transient·Uncertain)는 그대로 — 503 으로 PG 가 다시 보낸다
    snap = _fetch(payment)
    if snap is None:
        return WebhookOutcome("ok", _fresh(payment))
    try:
        result = _settle(payment, snap)
    except PaymentMismatch:
        _remember(endpoint, payment, event_id)
        raise
    _remember(endpoint, payment, event_id)
    return WebhookOutcome("ok", result, applied=result.version != before)


def _remember(endpoint: WebhookEndpoint, payment: Payment, event_id: str | None) -> None:
    if not event_id:
        return
    try:
        with transaction.atomic():
            PaymentEvent(
                adapter=endpoint.adapter,
                account_id=endpoint.account_id,
                event_id=event_id,
                payment=payment,
                received_at=now(),
            ).save(force_insert=True)
    except IntegrityError:
        pass  # 동시에 같은 id 가 먼저 기록됐다 — 둘 다 같은 결과를 저장했다


# --- 환불 ---


def _held(payment: Payment) -> int:
    total = Refund.objects.filter(payment=payment, status__in=HOLDING).aggregate(n=Sum("amount"))[
        "n"
    ]
    return int(total or 0)


def request_refund(
    principal: Principal,
    payment_id: str,
    *,
    amount: int,
    reason: str,
    idempotency_key: str,
) -> Refund:
    """환불을 요청한다 — 환불 가능액을 **예약**(`reserved`)하고 PG 에 취소를 보낸다.

    결제 행을 잠가 환불 가능액 = 결제 금액 − (완료 + 예약 + 요청 + 모름 환불 합)을 계산한다. 같은
    `idempotency_key` 는 먼저 만든 환불을 그대로(PG 취소 1번). 응답을 잃으면 `unknown` 으로 예약을
    쥔 채 재조회로 확정한다."""
    require(principal, SCOPE_REFUND)
    if amount <= 0:
        raise RefundNotAllowed("환불 금액은 0 보다 커야 한다", extra={"reason": "exceeds"})
    key = idempotency_key.strip()
    if not key or len(key) > 100:
        raise RefundNotAllowed("멱등 키가 필요하다", extra={"reason": "idempotency"})
    with transaction.atomic():
        payment = Payment.objects.select_for_update().filter(pk=payment_id).first()
        if payment is None:
            raise NotFound("결제가 없다")
        earlier = Refund.objects.filter(idempotency_key=key).first()
        if earlier is not None:
            if earlier.payment_id != payment.pk or earlier.amount != amount:
                raise RefundNotAllowed(
                    "같은 멱등 키로 다른 환불을 요청했다", extra={"reason": "idempotency"}
                )
            created = None
            refund = earlier
        else:
            if payment.status not in (_P.PAID, _P.PARTIAL_CANCELLED):
                raise RefundNotAllowed(
                    "환불할 수 없는 결제 상태", extra={"reason": "state", "status": payment.status}
                )
            if amount != payment.amount and not _supports(payment, PARTIAL_CANCEL):
                raise RefundNotAllowed(
                    "이 결제 대행사는 부분 환불을 쓰지 않는다", extra={"reason": "partial"}
                )
            available = payment.amount - _held(payment)
            if amount > available:
                raise RefundNotAllowed(
                    "환불 가능액을 넘는다", extra={"reason": "exceeds", "available": str(available)}
                )
            check_refund(payment, amount)  # 결제 잠금 안·예약 앞 — 던지면 예약도 PG 호출도 없다
            refund = Refund(
                payment=payment,
                amount=amount,
                reason=reason[:200],
                requested_by_user=principal.user_id or principal.sub,
                idempotency_key=key,
                created_at=now(),
            )
            REFUNDS.check_initial(_R.RESERVED, refund)
            refund.save(force_insert=True)
            _audit_refund(refund, "", by=principal)
            created = refund
    if created is None:
        return _resume_refund(refund)
    return execute_refund(created)


def _resume_refund(refund: Refund) -> Refund:
    """같은 멱등 키의 재요청 — 끝난 환불은 그대로, 확정 못 한 환불은 재조회로 잇는다."""
    if refund.status == _R.RESERVED:
        return execute_refund(refund)
    if refund.status in (_R.REQUESTED, _R.UNKNOWN):
        reconcile_refunds(refund.payment)
        return get_scoped(Refund, refund.pk)
    return refund


def _move_refund(refund: Refund, edge: str, **fields: object) -> bool:
    """환불 전이 하나 — 읽은 판(`version`)과 지금 상태(간선의 출발 상태)가 같을 때만 쓰고 메모리의
    행에도 옮긴다. 0행이면 다른 쪽이 먼저 움직였다(False)."""
    before = refund.status
    with transaction.atomic():
        changed = REFUNDS.transition(
            Refund.objects,
            refund.pk,
            edge,
            guard=Q(version=refund.version),
            version=refund.version + 1,
            **fields,
        )
        if changed:
            REFUNDS.mirror(refund, edge, version=refund.version + 1, **fields)
            if refund.status in _AUDITED_REFUND:
                _audit_refund(refund, before)
    return bool(changed)


_AUDITED_REFUND = (_R.COMPLETED, _R.FAILED, _R.UNKNOWN)  # requested·reserved 복귀는 재시도 소음


def _audit_refund(refund: Refund, before: str, *, by: Principal | None = None) -> None:
    """환불 상태 변화 한 건의 업무 감사. 사유 원문·PG 취소 id 는 넣지 않는다 — 요청자는 meta 의
    `by`."""
    trail.record(
        f"payments.refund.{refund.status}",
        target_type="refund",
        target_id=refund.pk,
        changes={"status": (before, refund.status)},
        meta={
            "payment": refund.payment_id,
            "amount": refund.amount,
            **(trail.by(by) if by is not None else {}),
        },
    )


def _lock_payment(payment_id: str) -> None:
    """결제 행 잠금 — 환불 완료의 귀속(완료 합 읽기 → 대기 환불 완료)을 한 줄로 세운다."""
    Payment.objects.select_for_update().filter(pk=payment_id).first()


def execute_refund(refund: Refund) -> Refund:
    """예약된 환불을 PG 에 보낸다 — 결과로 completed·failed·unknown 이 된다."""
    payment = refund.payment
    if not _move_refund(
        refund, "request"
    ):  # 다른 쪽이 이미 보냈다 — 같은 멱등 키라 PG 취소는 한 번
        return get_scoped(Refund, refund.pk)
    read = _fresh(payment)
    try:
        snap = _gateway(read).cancel(read, refund.amount, refund.reason, refund.idempotency_key)
    except Transient:
        # 요청이 나가지 않았다 — 예약으로 되돌려 다시 보낼 수 있게 한다
        _move_refund(refund, "unsent")
        raise
    except Uncertain:
        _refund_unknown(refund)
        reconcile_refunds(payment)
        return get_scoped(Refund, refund.pk)
    except GatewayRejected as error:
        if error.pg_code == ALREADY_CANCELED:
            _refund_unknown(refund)
            reconcile_refunds(payment)
            return get_scoped(Refund, refund.pk)
        _refund_failed(refund)
        raise
    reasons = _compare(read, snap)
    if reasons:
        # PG 응답이 이 결제의 것이 아니다 — 환불을 완료로 쓰지 않고(정산 환불액에 들어간다)
        # 예약을 쥔 채 `unknown` 으로 둔다. 표시·운영 알림을 남기고, 확인한 뒤 재조회가 확정한다
        _refund_unknown(refund)
        _flag_mismatch(read, reasons)
        return get_scoped(Refund, refund.pk)
    _refund_completed(refund, snap)
    with contextlib.suppress(PaymentMismatch):
        _settle(read, snap)
    return get_scoped(Refund, refund.pk)


def _refund_unknown(refund: Refund) -> None:
    if _move_refund(refund, "to_unknown"):
        ops.error("환불 %s: 응답을 받지 못했다 — 재조회로 확정한다", refund.pk)


def _refund_failed(refund: Refund) -> None:
    _move_refund(refund, "fail")


def _refund_completed(refund: Refund, snap: PgSnapshot, *, cancel_id: str = "") -> bool:
    """환불 완료 저장 + 사건. `snap` 의 취소 중 이 환불 금액에 맞는 것을 PG 취소 id 로 쓴다.
    결제 행을 잠그고 쓴다 — 대조(`reconcile_refunds`)가 읽은 완료 합과 어긋나지 않는다."""
    pg_cancel = cancel_id or next(
        (c.id for c in reversed(snap.cancels) if c.amount == refund.amount), ""
    )
    with transaction.atomic():
        _lock_payment(refund.payment_id)
        if not _move_refund(refund, "complete", pg_cancel_id=pg_cancel, completed_at=now()):
            return False
        emit(
            REFUND_COMPLETED,
            payload={
                "refund": refund.pk,
                "payment": refund.payment_id,
                "amount": refund.amount,
            },
            aggregate=refund,
            event_id=f"{refund.pk}:completed",
        )
    return True


def reconcile_refunds(payment: Payment) -> Payment:
    """확정 못 한 환불(`requested`·`unknown`)을 PG 취소 합계로 확정하고 결제를 저장한다.

    PG 가 말하는 취소 합계에서 이미 완료한 환불 합을 뺀 만큼을, 오래된 환불부터 금액이 맞는 대로
    완료로 옮긴다. 남은 환불은 아직 PG 에 없다 — 그대로 둔다(24시간 뒤 운영 알림). 응답이 이 결제와
    맞지 않으면(결속 불일치) 어느 환불도 완료하지 않고 `PaymentMismatch` 를 올린다."""
    current = _fresh(payment)
    try:
        snap = _fetch(current)
    except (Transient, Uncertain):
        return current
    if snap is None:
        return current
    reasons = _compare(current, snap)
    if reasons:
        raise _flag_mismatch(current, reasons)
    with transaction.atomic():
        # 완료 합과 대기 목록을 결제 행 잠금 아래서 읽는다 — 같은 PG 취소액을 두 환불에 못 쓰게
        _lock_payment(current.pk)
        done = int(
            Refund.objects.filter(payment=current, status=_R.COMPLETED).aggregate(n=Sum("amount"))[
                "n"
            ]
            or 0
        )
        surplus = snap.cancelled - done
        waiting = Refund.objects.filter(
            payment=current, status__in=(_R.REQUESTED, _R.UNKNOWN)
        ).order_by("created_at", "pk")
        for refund in waiting:
            if refund.amount <= surplus:
                _refund_completed(refund, snap)
                surplus -= refund.amount
    return _settle(current, snap)


# --- 주기 재조회 ---


@dataclass(frozen=True, slots=True)
class RefetchReport:
    checked: int
    changed: int
    stuck: int


def refetch_open(*, limit: int = 200) -> RefetchReport:
    """문맥 테넌트의 미확정 결제(pending·waiting_deposit·unknown)와 확정 못 한
    환불(requested·unknown)이
    있는 결제를 PG 에서 다시 조회해 저장하고, 오래 예약에 머문 환불(`reserved`)은 다시 보낸다.
    24시간 넘게 미확정이면 운영 알림 — 결제가 미확정이거나, 결제 상태와 무관하게 `unknown` 환불이
    24시간 넘게 남았을 때."""
    at = now()
    cutoff = at - STUCK_AFTER
    open_refunds = Refund.objects.filter(status__in=(_R.REQUESTED, _R.UNKNOWN)).values("payment")
    rows = Payment.objects.filter(Q(status__in=UNSETTLED) | Q(pk__in=open_refunds)).order_by(
        "created_at", "pk"
    )[:limit]
    checked = changed = stuck = 0
    for payment in rows:
        checked += 1
        before = payment.version
        try:
            result = reconcile_refunds(payment) if _has_open_refund(payment) else refetch(payment)
        except (Transient, Uncertain):
            result = payment
        except PaymentMismatch:
            continue
        if result.version != before:
            changed += 1
        if result.status in UNSETTLED and result.created_at < cutoff:
            stuck += 1
            ops.error("결제 %s: 24시간 넘게 확정되지 않았다(%s)", result.pk, result.status)
        elif _has_stuck_unknown_refund(result, cutoff):
            stuck += 1
            ops.error("결제 %s: 환불이 24시간 넘게 확정되지 않았다(unknown)", result.pk)
    sent = _resend_reserved(at, limit)
    return RefetchReport(checked + sent.checked, changed + sent.changed, stuck + sent.stuck)


def _resend_reserved(at: datetime, limit: int) -> RefetchReport:
    """예약에 머문 환불을 PG 에 다시 보낸다 — 같은 멱등 키라 PG 취소는 한 번이고,
    `reserved→requested`
    전이가 조건부라 호출한 쪽과 겹쳐도 한쪽만 보낸다. 못 보내면(`Transient`) 예약으로 남는다."""
    due = (
        Refund.objects.filter(status=_R.RESERVED, created_at__lte=at - RESERVED_GRACE)
        .select_related("payment")
        .order_by("created_at", "pk")[:limit]
    )
    checked = changed = stuck = 0
    for refund in due:
        checked += 1
        try:
            result = execute_refund(refund)
        except (Transient, GatewayRejected):
            result = refund
        if result.status != _R.RESERVED:
            changed += 1
        elif refund.created_at < at - STUCK_AFTER:
            stuck += 1
            ops.error("환불 %s: 24시간 넘게 PG 에 보내지 못했다", refund.pk)
    return RefetchReport(checked, changed, stuck)


def _has_stuck_unknown_refund(payment: Payment, cutoff: datetime) -> bool:
    """결제 상태와 무관하게 — 결제는 `paid` 여도 환불이 `unknown` 으로 오래 남을 수 있다."""
    return Refund.objects.filter(payment=payment, status=_R.UNKNOWN, created_at__lt=cutoff).exists()


def _has_open_refund(payment: Payment) -> bool:
    return Refund.objects.filter(payment=payment, status__in=(_R.REQUESTED, _R.UNKNOWN)).exists()


# --- 미확정 기록(kit_check·kit_slots accounts) ---


def _pending() -> list[Pending]:
    every = Payment._base_manager  # check_tenancy: allow — 점검·kit_slots accounts 는 모든 테넌트
    rows = (
        every.filter(status__in=UNSETTLED)
        .values("tenant_id", "adapter", "account_id")
        .annotate(n=Count("pk"))
        .order_by("tenant_id", "adapter", "account_id")
    )
    found = [
        Pending(
            "payments.payment",
            str(r["tenant_id"]),
            slots.gateway.name,
            r["adapter"],
            r["account_id"],
            r["n"],
        )
        for r in rows
    ]
    every_refund = Refund._base_manager  # check_tenancy: allow — 점검은 모든 테넌트
    refunds = (
        every_refund.filter(status__in=(_R.RESERVED, _R.REQUESTED, _R.UNKNOWN))
        .values("tenant_id", "payment__adapter", "payment__account_id")
        .annotate(n=Count("pk"))
        .order_by("tenant_id", "payment__adapter", "payment__account_id")
    )
    found += [
        Pending(
            "payments.refund",
            str(r["tenant_id"]),
            slots.gateway.name,
            r["payment__adapter"],
            r["payment__account_id"],
            r["n"],
        )
        for r in refunds
    ]
    return found


def _unassigned() -> list[Unassigned]:
    return []  # 결제는 첫 PG 호출 전에 계정을 고정한다 — 미배정 행이 없다


def _assign(tenant: Tenant, slot: str, key: str, ref: AccountRef) -> int:
    return 0


def record_source() -> RecordSource:
    return RecordSource(_pending, _unassigned, _assign)
